"""Verificação da observação do estudo de subidas explosivas: SHORT de ações que abrem com gap ≥ 10% depois de um
pico de volume na véspera (volume ≥ 3× a média de 20 dias). Entrada na abertura, saída no fecho de D (h=0) ou
h sessões depois.

  python -m radar.backtest.short_fade

ATENÇÃO: esta regra foi encontrada a olhar para todo o histórico (2022–2026); não há período fora da amostra.
Este script testa robustez (custos realistas, squeeze, concentração, consistência), não valida a regra.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timezone

import polars as pl

from radar.backtest import data, engine
from radar.backtest.explosive import stock_days

HOLDS = (0, 1, 2, 3, 5)
BORROW_ANNUAL = (0.10, 0.50, 1.00, 2.00)  # ações "quentes" depois de um gap costumam ser hard-to-borrow


def candidates(days: pl.DataFrame, min_gap: float = 0.10, min_volx: float = 3.0) -> pl.DataFrame:
    return days.filter((pl.col("gap") >= min_gap) & (pl.col("vol_x_prev") >= min_volx))


def short_returns(c: pl.DataFrame, borrow_annual: float, slippage: float = 0.005, stop: float | None = None) -> pl.DataFrame:
    """Retorno do SHORT (positivo = ganho). Custos: ida e volta pela liquidez + slippage na abertura + empréstimo.

    stop: se o máximo de qualquer dia até à saída ultrapassar entrada × (1 + stop), fecha nesse nível (perda = stop
    + slippage), sem esperar pelo fecho — aproximação conservadora (assume execução no nível do stop).
    """
    base = c["liq"].replace_strict(engine.LIQ_COST_BPS, return_dtype=pl.Float64) / 1e4 + slippage
    out = c.with_columns(_c=base)
    cols = {}
    for h in HOLDS:
        exit_close = pl.col("close") if h == 0 else pl.col(f"close_f{h}")
        r = -(exit_close / pl.col("open") - 1) - pl.col("_c") - borrow_annual * max(h, 1) / 252
        if stop is not None:
            hi = pl.max_horizontal([pl.col("high")] + [pl.col(f"high_f{k}") for k in range(1, h + 1)])
            stopped = hi >= pl.col("open") * (1 + stop)
            r = pl.when(exit_close.is_null()).then(None).when(stopped).then(
                -stop - 2 * pl.col("_c") - borrow_annual * max(h, 1) / 252).otherwise(r)
        cols[f"s_{h}"] = r.clip(-5, 1)
    return out.with_columns(**cols)


def stats(x: pl.Series) -> dict:
    x = x.drop_nulls()
    n = x.len()
    if n < 2:
        return {"n": n}
    sd = x.std()
    return {"n": n, "mean": x.mean(), "median": x.median(), "t": x.mean() / sd * math.sqrt(n) if sd else None,
            "hit": (x > 0).mean(), "p01": x.quantile(0.01), "worst": x.min()}


def pct(x, nd=2):
    return "—" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x * 100:+.{nd}f}%"


def portfolio(c: pl.DataFrame, col: str, h: int, spy: pl.DataFrame, max_per_day: int = 5, size: float = 0.05) -> dict:
    """Dimensionamento fixo: cada short usa `size` (5%) do capital; até max_per_day por dia (os de maior gap); o resto
    fica em caixa. Capital em blocos de max(h,1) sessões: retorno do bloco = size × Σ retornos dos trades do bloco
    (a perda de um squeeze fica limitada ao peso da posição × perda). Compara com o SPY comprado e mantido."""
    step = max(h, 1)
    t = (c.filter(pl.col(col).is_not_null()).sort("gap", descending=True)
         .group_by("date", maintain_order=True).head(max_per_day))
    sess = spy.sort("date").with_columns(block=(pl.int_range(pl.len()) // step))
    blocks = sess.group_by("block").agg(c0=pl.col("close").first(), c1=pl.col("close").last()).sort("block") \
        .with_columns(sr=(pl.col("c1") / pl.col("c1").shift(1) - 1).fill_null(pl.col("c1") / pl.col("c0") - 1))
    # sem alavancagem: o total vendido num bloco nunca passa de 100% do capital (peso = min(5%, 1/n))
    m = t.join(sess.select("date", "block"), on="date").group_by("block").agg(
        r=(pl.col(col).sum() * pl.min_horizontal(pl.lit(size), 1.0 / pl.len())).clip(-1.0, None), n=pl.len())
    j = blocks.join(m, on="block", how="left").with_columns(pl.col("r").fill_null(0.0), pl.col("n").fill_null(0)) \
        .sort("block").with_columns(eq=(1 + pl.col("r")).cum_prod(), seq=(1 + pl.col("sr")).cum_prod())
    j = j.with_columns(dd=1 - pl.col("eq") / pl.col("eq").cum_max())
    years = sess.height / 252
    tot, stot = float(j["eq"][-1] - 1), float(j["seq"][-1] - 1)
    return {"total": tot, "spy": stot, "cagr": (1 + tot) ** (1 / years) - 1 if tot > -1 else -1.0,
            "max_dd": float(j["dd"].max()), "trades": int(j["n"].sum()), "blocks_ruined": int((j["r"] <= -0.5).sum())}


def main() -> int:
    from radar.core.config import settings
    s = settings()
    root = s.data_dir / "backtest"
    snap, hist = root / "snapshot", root / "history"
    meta = data.meta_from_tickers(data.load_tickers(snap))
    stocks = {t for t, m in meta.items() if m.get("type") in ("CS", "ADRC")}
    splits = pl.read_parquet(hist / "massive_splits.parquet")
    prices = pl.read_parquet(snap / "prices_daily.parquet", columns=["ticker", "date", "open", "high", "close", "volume"])
    days = stock_days(prices, splits, stocks)
    # máximos dos dias seguintes (para squeeze/stop) e preço real na abertura
    hf = prices.filter(pl.col("ticker").is_in(list(stocks))).select("ticker", pl.col("date").cast(pl.Date), "high") \
        .sort("ticker", "date").with_columns(**{f"high_f{k}": pl.col("high").shift(-k).over("ticker") for k in range(1, 6)}) \
        .drop("high")
    days = days.join(hf, on=["ticker", "date"], how="left").with_columns(
        open_raw=pl.col("open") * pl.col("prev_raw") / pl.col("prev_close"))
    spy = prices.filter(pl.col("ticker") == "SPY").select(pl.col("date").cast(pl.Date), "close")
    del prices
    allc = candidates(days)
    L = [f"# Short de gaps após pico de volume — verificação ({datetime.now(timezone.utc).date()})", "",
         "Regra: gap na abertura ≥ +10% e volume da véspera ≥ 3× a média de 20 dias → **vender a descoberto na "
         "abertura**, recomprar no fecho do dia (0) ou h sessões depois. Ganho positivo = a ação desceu.", "",
         "> ⚠️ Regra encontrada a olhar para todo o histórico: **não há período fora da amostra**. Isto testa "
         "robustez, não valida. Só paper trading futuro pode confirmar.", ""]

    def table(title, variants):
        L.extend([f"## {title}", "", "| Variante | n | Dia | 1 | 2 | 3 | 5 sessões | Hit (5) | Pior 1% (5) | Pior trade (5) |",
                  "|---|---|---|---|---|---|---|---|---|---|"])
        for name, df in variants:
            st = {h: stats(df[f"s_{h}"]) for h in HOLDS}
            cells = " | ".join(f"{pct(st[h].get('mean'))} (t {st[h].get('t') or 0:.1f})" for h in HOLDS)
            L.append(f"| {name} | {st[5].get('n', 0):,} | {cells} | {(st[5].get('hit') or 0) * 100:.0f}% | "
                     f"{pct(st[5].get('p01'), 0)} | {pct(st[5].get('worst'), 0)} |")
        L.append("")

    f5 = allc.filter(pl.col("open_raw") >= 5)
    f2 = allc.filter(pl.col("open_raw") >= 2)
    table("1. Preço real e custo de empréstimo (anual)", [
        ("preço ≥ $2, empréstimo 10%", short_returns(f2, 0.10)),
        ("preço ≥ $5, empréstimo 10%", short_returns(f5, 0.10)),
        *[(f"preço ≥ $5, empréstimo {int(b * 100)}%", short_returns(f5, b)) for b in BORROW_ANNUAL[1:]],
    ])
    base = short_returns(f5, 0.50)  # cenário central: hard-to-borrow a 50%/ano
    table("2. Liquidez (preço ≥ $5, empréstimo 50%)", [(f"liquidez {q}", base.filter(pl.col("liq") == q)) for q in ("L", "M", "S")])
    table("3. Por ano (preço ≥ $5, empréstimo 50%)", [(str(y), base.filter(pl.col("date").dt.year() == y))
                                                      for y in sorted(base["date"].dt.year().unique().to_list())])
    table("4. Stop-loss contra squeezes (preço ≥ $5, empréstimo 50%)", [
        ("sem stop", base), ("stop +15%", short_returns(f5, 0.50, stop=0.15)), ("stop +30%", short_returns(f5, 0.50, stop=0.30))])
    # concentração e colapsos
    conc = base.filter(pl.col("s_5").is_not_null()).group_by("ticker").agg(n=pl.len(), soma=pl.col("s_5").sum()) \
        .sort("soma", descending=True)
    tot = base["s_5"].drop_nulls().sum()
    no_crash = base.filter(pl.col("close_f5") / pl.col("open") - 1 > -0.6)
    L.extend(["## 5. Concentração e dependência de colapsos (preço ≥ $5, empréstimo 50%, 5 sessões)", "",
              f"- Tickers distintos: {conc.height:,}; os 10 maiores contribuem {conc.head(10)['soma'].sum() / tot * 100:.0f}% "
              f"do ganho total; os 50 maiores {conc.head(50)['soma'].sum() / tot * 100:.0f}%.",
              f"- Sem os trades em que a ação caiu ≥ 60%: média {pct(no_crash['s_5'].mean())} (n={no_crash.height:,}).",
              f"- Top 10: " + ", ".join(f"{r['ticker']} ({r['n']})" for r in conc.head(10).iter_rows(named=True)), ""])
    # carteira
    L.extend(["## 6. Carteira (5% do capital por short, até 5 por dia, resto em caixa, preço ≥ $5)", "",
              "| Cenário | Detenção | Total | SPY | CAGR | Max DD | Trades | Blocos com −50% ou pior |", "|---|---|---|---|---|---|---|---|"])
    for name, df in (("empréstimo 50%, sem stop", base), ("empréstimo 50%, stop +30%", short_returns(f5, 0.50, stop=0.30)),
                     ("empréstimo 100%, stop +30%", short_returns(f5, 1.00, stop=0.30))):
        for h in (0, 1, 5):
            p = portfolio(df, f"s_{h}", h, spy)
            L.append(f"| {name} | {h} | {pct(p['total'], 0)} | {pct(p['spy'], 0)} | {pct(p['cagr'], 0)} | "
                     f"{p['max_dd'] * 100:.0f}% | {p['trades']:,} | {p['blocks_ruined']} |")
    L.extend(["", "## Limitações", "",
              "- Disponibilidade para short (locate) não é observável no histórico: muitas destas ações não estariam "
              "disponíveis, ou só com custos acima de 100%/ano. A Alpaca só permite short em ações easy-to-borrow.",
              "- Entrada ao preço de abertura oficial: num gap, o primeiro preço executável pode ser pior (assumidos 50 pb).",
              "- O stop assume execução exatamente no nível; em squeezes há saltos acima do stop (perdas maiores).",
              "- Shorts têm perda ilimitada; a coluna 'pior trade' mostra o que um único squeeze faz."])
    md = "\n".join(L) + "\n"
    out = root / "reports"
    (out / f"short_fade_{date.today().isoformat()}.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
