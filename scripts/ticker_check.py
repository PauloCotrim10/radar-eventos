"""Corre uma lista de tickers pelo radar: sinais guardados (90 dias), score composto e money flow (protótipo J).

Uso: python scripts/ticker_check.py NVDA CRDO SPCX ...
Nota: abre a DuckDB; se a tarefa agendada estiver a correr, pará-la antes (Stop-ScheduledTask RadarEventos).
Os tickers não são guardados em lado nenhum.
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar.core.config import settings  # noqa: E402
from radar.core.logging import setup_logging  # noqa: E402
from radar.core.scoring import ScoringConfig, score_ticker  # noqa: E402
from radar.core.store import Store  # noqa: E402
from radar.sources.massive import MassiveSource  # noqa: E402
from radar.sources.quiver import QuiverSource  # noqa: E402


def money_flow(m: MassiveSource, t: str, spy: pl.DataFrame) -> dict:
    bars = m.daily_bars(t, date.today() - timedelta(days=200), date.today())
    if bars.height < 25:
        return {"sessoes": bars.height}
    df = (bars.sort("date").join(spy, on="date", how="left")
          .with_columns(ret=pl.col("close").pct_change(), spy_ret=pl.col("spy").pct_change(),
                        avg20=pl.col("volume").rolling_mean(20).shift(1),
                        mfm=((pl.col("close") - pl.col("low")) - (pl.col("high") - pl.col("close")))
                        / (pl.col("high") - pl.col("low"))))
    df = df.with_columns(vol_x=pl.col("volume") / pl.col("avg20"),
                         obv=(pl.when(pl.col("ret") > 0).then(pl.col("volume"))
                              .when(pl.col("ret") < 0).then(-pl.col("volume")).otherwise(0)).cum_sum(),
                         mfv=pl.col("mfm").fill_nan(0) * pl.col("volume"))
    df = df.with_columns(cmf20=pl.col("mfv").rolling_sum(20) / pl.col("volume").rolling_sum(20))
    last = df.row(-1, named=True)
    m1 = df.tail(22)
    big = m1.filter(pl.col("vol_x") >= 2)
    return {
        "sessoes": df.height,
        "close": last["close"], "data": last["date"],
        "ret_1m": m1["close"][-1] / m1["close"][0] - 1,
        "spy_1m": m1["spy"][-1] / m1["spy"][0] - 1 if m1["spy"][0] else None,
        "cmf20": last["cmf20"],
        "obv20_pct": (df["obv"][-1] - df["obv"][-21]) / df["volume"].tail(20).sum(),
        "acc_dias": big.filter(pl.col("ret") >= 0).height,
        "dist_dias": big.filter(pl.col("ret") < 0).height,
        "dollar_vol": (df["close"] * df["volume"]).tail(20).mean(),
    }


def flow_label(mf: dict) -> str:
    c = mf.get("cmf20")
    if c is None:
        return "n/d"
    if c > 0.05 and mf["obv20_pct"] > 0:
        return "acumulação"
    if c < -0.05 and mf["obv20_pct"] < 0:
        return "distribuição"
    return "neutro/misto"


def main(tickers: list[str]) -> None:
    s = settings()
    setup_logging(s.secrets.all_values())
    m = MassiveSource(s.secrets.massive_api_key, cache_dir=s.cache_dir)
    q = QuiverSource(s.secrets.quiver_api_key, cache_dir=s.cache_dir)
    store = Store(s.db_path)
    cfg = ScoringConfig.from_settings(s.raw)
    now = datetime.now(timezone.utc)
    spy = m.daily_bars("SPY", date.today() - timedelta(days=200), date.today()).select("date", pl.col("close").alias("spy"))
    f13 = q.sec13f_changes()
    offx = q.off_exchange()

    for t in tickers:
        t = t.upper()
        try:
            d = m.ticker_details(t)
        except Exception as exc:  # noqa: BLE001
            print(f"\n### {t}: não encontrado na Massive ({str(exc)[:80]})")
            continue
        mc = d.get("market_cap")
        print(f"\n### {t} — {d.get('name')} · {d.get('type')} · {d.get('primary_exchange')}"
              f" · cap {mc/1e9:,.0f} B$" if mc else f"\n### {t} — {d.get('name')} · cap n/d")
        sigs = store.load_signals(since=now - timedelta(days=90), until=now, ticker=t)
        ts = score_ticker(t, sigs, cfg, now)
        print(f"  Score radar: {ts.score:.0f} ({ts.direction.value}) · componentes {ts.components or '-'}")
        for sg in sorted(sigs, key=lambda x: x.public_time, reverse=True)[:4]:
            keep = {k: v for k, v in sg.meta.items() if k in ("n_insiders", "total_value", "titles", "members",
                                                                 "amount_min", "total", "materiality")}
            print(f"   • {sg.public_time:%Y-%m-%d} {sg.strategy}/{sg.event_type} {sg.direction.value} "
                  f"força {sg.strength:.0f} {keep}")
        mf = money_flow(m, t, spy)
        if mf.get("cmf20") is not None:
            print(f"  Money flow: {flow_label(mf)} · CMF20 {mf['cmf20']:+.2f} · OBV20 {mf['obv20_pct']:+.0%} do volume"
                  f" · dias volume≥2x (1m): {mf['acc_dias']} acum / {mf['dist_dias']} dist")
            print(f"  Preço {mf['close']:.2f} ({mf['data']}) · 1 mês {mf['ret_1m']:+.1%} vs SPY {mf['spy_1m']:+.1%}"
                  f" · volume médio ${mf['dollar_vol']/1e9:.2f}B/dia")
        else:
            print(f"  Money flow: histórico insuficiente ({mf.get('sessoes')} sessões)")
        if not f13.is_empty():
            sub = f13.filter(pl.col("Ticker") == t)
            if sub.height:
                ch = sub["Change"].cast(pl.Float64)
                print(f"  13F (entregas dos últimos ~2 dias): {sub.height} fundos · "
                      f"{(ch > 0).sum()} compram / {(ch < 0).sum()} vendem · líquido ${ch.sum()/1e6:+,.1f}M")
        if not offx.is_empty():
            sub = offx.filter(pl.col("Ticker") == t)
            if sub.height:
                print(f"  Off-exchange {sub['Date'][0]}: DPI {float(sub['DPI'][0]):.2f}")
    store.close()


if __name__ == "__main__":
    main(sys.argv[1:])
