"""Orquestração do backtest e relatório.

  python -m radar.backtest snapshot             exporta prices_daily + tickers (com a tarefa parada, segundos)
  python -m radar.backtest run [--refresh]      histórico de sinais + event study + relatório
"""

from __future__ import annotations

import argparse
import json
import math
from datetime import date, datetime, timezone
from pathlib import Path

import polars as pl

from radar.backtest import data, engine, signals
from radar.core.logging import get_logger

log = get_logger("backtest")
H = 20  # horizonte principal (sessões)


def group_key() -> pl.Expr:
    """Estratégia de avaliação: módulo, e no money flow / 8-K o sub-sinal; separada por direção."""
    base = pl.when(pl.col("strategy").is_in(["money_flow"])).then(
        pl.concat_str([pl.col("strategy"), pl.lit(":"), pl.col("sub_type").str.replace("sched_13[dg]", "sched_13dg")]))
    return base.otherwise(pl.col("strategy")).alias("strat")


def build_signals(s, snap: Path, cache: Path, meta: dict, px: pl.DataFrame, refresh: bool,
                  only: set[str] | None) -> pl.DataFrame:
    from radar.sources.quiver import QuiverSource
    from radar.sources.sec_edgar import SecEdgarSource
    quiver = QuiverSource(s.secrets.quiver_api_key, s.get("sources.quiver.base_url"),
                          s.get("sources.quiver.max_requests_per_minute", 30), None)
    sec = SecEdgarSource(s.secrets.sec_user_agent, s.get("sources.sec_edgar.max_requests_per_second", 8), s.cache_dir)
    strat = s.get("strategies", {})
    want = lambda k: only is None or k in only  # noqa: E731
    frames = []
    if want("insiders"):
        raw = data.quiver_insiders(quiver, cache, refresh)
        frames.append(signals.insiders(raw, meta, strat.get("insiders", {}), signals.TrailingReturn(px)))
        log.info("bt_signals", strategy="insiders", n=frames[-1].height, raw=raw.height)
    if want("contracts"):
        raw = data.quiver_contracts(quiver, cache, refresh)
        frames.append(signals.contracts(raw, meta, strat.get("contracts", {})))
        log.info("bt_signals", strategy="contracts", n=frames[-1].height, raw=raw.height)
    if want("congress"):
        raw = data.quiver_congress(quiver, cache, refresh)
        frames.append(signals.congress(raw, meta, strat.get("congress", {})))
        log.info("bt_signals", strategy="congress", n=frames[-1].height, raw=raw.height)
    if want("sec_8k"):
        ciks = {str(m["cik"]).zfill(10): t for t, m in meta.items() if m.get("cik") and m.get("cap_bucket")}
        raw = data.sec_8k(sec, ciks, cache, refresh)
        frames.append(signals.eightk(raw, meta))
        log.info("bt_signals", strategy="sec_8k", n=frames[-1].height, raw=raw.height)
    if want("earnings_reaction"):
        ciks = {str(m["cik"]).zfill(10): t for t, m in meta.items() if m.get("cik") and m.get("cap_bucket")}
        raw = data.sec_8k(sec, ciks, cache, refresh)  # o mesmo histórico de 8-K (Item 2.02 = resultados)
        frames.append(signals.earnings_reaction(raw, px))
        log.info("bt_signals", strategy="earnings_reaction", n=frames[-1].height)
    if want("f13f") and (snap / "f13f_buys.parquet").exists():
        buys = pl.read_parquet(snap / "f13f_buys.parquet")
        fr = s.get("money_flow.sub_signals.f13f.fund_ranking", {}) or {}
        kw = {k: fr[k] for k in ("min_buys", "min_periods", "prior_buys", "alpha_scale", "weight_min", "weight_max")
              if k in fr}
        frames.append(signals.f13f_signals(buys, px, float(fr.get("top_weight", 1.5)), ranking_kw=kw))
        log.info("bt_signals", strategy="f13f", n=frames[-1].height, buys=buys.height,
                 last_filed=str(buys["filed"].max()) if buys.height else None)
    if want("sched_13dg"):
        raw = data.sec_13dg_index(sec, date(2021, 11, 29), date.today(), cache, refresh)
        frames.append(signals.sched_13dg(raw, meta, s.get("money_flow.sub_signals.sched_13d_13g", {})))
        log.info("bt_signals", strategy="sched_13dg", n=frames[-1].height, raw=raw.height)
    if want("volume_accumulation"):
        cfg = s.get("money_flow.sub_signals.volume_accumulation", {})
        full = (pl.scan_parquet(snap / "prices_daily.parquet")
                .select("ticker", "date", "high", "low", "close", "volume", "vwap")
                .filter(pl.col("ticker").is_in([t for t, m in meta.items() if m.get("type") in ("CS", "ADRC")]))
                .collect())
        frames.append(signals.accumulation(full, {t: m.get("cap_bucket") for t, m in meta.items()},
                                           int(cfg.get("avg_window_days", 20)), float(cfg.get("min_score", 50)),
                                           float(cfg.get("volume_multiple", 2.0))))
        del full
        log.info("bt_signals", strategy="volume_accumulation", n=frames[-1].height)
    sigs = pl.concat([f for f in frames if not f.is_empty()], how="vertical_relaxed")
    return sigs.unique("sid", keep="first")


def _r(x, nd=4):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), nd)


def evaluate(sigs: pl.DataFrame, px: pl.DataFrame, meta: dict) -> dict:
    cap = {t: m.get("cap_bucket") for t, m in meta.items()}
    sector = {t: m.get("sector") for t, m in meta.items()}
    ev = engine.event_returns(sigs.with_columns(group_key()), px, cap)
    ev = engine.add_confluence(ev, sigs)
    ev = ev.with_columns(sector=pl.col("ticker").replace_strict(sector, default=None, return_dtype=pl.Utf8))
    stocks = {t for t, m in meta.items() if m.get("type") in ("CS", "ADRC")}
    rnd = engine.event_returns(engine.random_like(ev.select("entry_date", "direction", "public_time", "strategy",
                                                            "strat", "ticker", "liq"), px, allowed=stocks, match="liq"),
                               px, cap)
    results = []
    for (strat, direction), g in ev.group_by(["strat", "direction"]):
        full = engine.summarize(g, ["strat"], H)
        full = full.row(0, named=True) if full.height else {}
        horizons = {h: (engine.summarize(g, ["strat"], h).row(0, named=True) if engine.summarize(g, ["strat"], h).height else {})
                    for h in engine.HORIZONS}
        oos_df, chosen = engine.walk_forward(g, H)
        oos = engine.summarize(oos_df, ["strat"], H).row(0, named=True) if not oos_df.is_empty() else None
        rg = rnd.filter((pl.col("strat") == strat) & (pl.col("direction") == direction))
        rmean = rg[f"abn_spy_{H}"].drop_nulls().mean() if rg.height else None
        edge = (full.get("mean") - rmean) if (full.get("mean") is not None and rmean is not None) else None
        et = engine.edge_t(g[f"abn_spy_{H}"], rg[f"abn_spy_{H}"]) if rg.height else None
        curve = engine.cohort_curve(g, H)
        ok, why = engine.approve(full, oos, edge, curve)
        by_event = engine.summarize(g, ["event_type"], H).sort("n", descending=True).head(8)
        by_cap = engine.summarize(g.with_columns(pl.col("cap").fill_null("?")), ["cap"], H)
        conf = engine.summarize(g, ["confluence"], H)
        results.append({
            "strategy": strat, "direction": direction, "approved": ok, "reasons": why,
            "full": {k: _r(v) for k, v in full.items() if k != "strat"},
            "horizons": {h: {k: _r(v) for k, v in r.items() if k in ("n", "mean", "hit", "t", "mean_iwm")}
                         for h, r in horizons.items()},
            "oos": {k: _r(v) for k, v in (oos or {}).items() if k != "strat"}, "wf_thresholds": chosen,
            "random_mean": _r(rmean), "edge_vs_random": _r(edge), "edge_t": _r(et, 2), "curve": {k: _r(v) for k, v in curve.items()},
            "first": str(g["entry_date"].min()), "last": str(g["entry_date"].max()),
            "by_event": by_event.to_dicts(), "by_cap": by_cap.to_dicts(), "confluence": conf.to_dicts(),
        })
    results.sort(key=lambda r: (not r["approved"], -(r["full"].get("t") or -99)))
    by_sector = engine.summarize(ev.filter(pl.col("sector").is_not_null()), ["sector"], H).sort("n", descending=True)
    return {"results": results, "n_signals": sigs.height, "n_trades": ev.height,
            "by_sector": by_sector.to_dicts(), "data_end": str(px["date"].max())}


def pct(x, nd=1):
    return "—" if x is None else f"{x * 100:+.{nd}f}%"


def report_md(res: dict, generated: str) -> str:
    L = [f"# Backtest do Radar de Eventos — {generated}", "",
         f"Sinais históricos: {res['n_signals']:,} · trades simulados (universo líquido point-in-time): "
         f"{res['n_trades']:,} · preços até {res['data_end']}.", "",
         "Retornos **anormais vs SPY, líquidos de custos** (ida e volta: large 10 pb, mid 20, small 40, micro 80, "
         "desconhecido 50), entrada no fecho da 1.ª sessão depois de o sinal ser público, horizonte principal "
         f"{H} sessões. Bear = posição vendida.", "",
         "**Critérios de aprovação:** n ≥ 30; média > 0 vs SPY e vs IWM; t ≥ 2; walk-forward (limiar de strength "
         "escolhido só com anos anteriores) com média > 0 fora da amostra; melhor que sinais aleatórios; max "
         "drawdown da carteira mensal < 15%.", "",
         "**Aleatório comparável:** para cada trade, uma ação comum (sem ETFs) líquida, da MESMA classe de market cap, "
         "no MESMO dia de entrada e na mesma direção. A diferença (\"vs aleatório\") isola o efeito do sinal da "
         "deriva do universo — no período o SPY subiu 54% e o IWM 21%, e uma small cap ao acaso perdeu para ambos.", "",
         "## Resumo", "",
         "| Estratégia | Dir. | n | Média 20d | Hit | t | vs IWM | Fora amostra (n) | vs aleatório (t) | Max DD | Aprovada |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in res["results"]:
        f, o, c = r["full"], r["oos"], r["curve"]
        L.append(f"| {r['strategy']} | {r['direction']} | {int(f.get('n') or 0):,} | {pct(f.get('mean'), 2)} | "
                 f"{(f.get('hit') or 0) * 100:.0f}% | {f.get('t') or 0:.1f} | "
                 f"{pct(f.get('mean_iwm'), 2)} | {pct(o.get('mean'), 2)} ({int(o.get('n') or 0):,}) | "
                 f"{pct(r['edge_vs_random'], 2)} ({r.get('edge_t') or 0:.1f}) | {pct(c.get('max_dd'), 0)} | "
                 f"{'✅' if r['approved'] else '❌'} |")
    ap = [f"{r['strategy']} ({r['direction']})" for r in res["results"] if r["approved"]]
    L += ["", f"**Aprovadas para paper trading:** {', '.join(ap) if ap else 'nenhuma'}.", ""]
    L += ["## Detalhe por estratégia", ""]
    for r in res["results"]:
        L.append(f"### {r['strategy']} — {r['direction']} {'✅' if r['approved'] else '❌'}")
        L.append(f"Período {r['first']} → {r['last']}." + (f" Falha: {'; '.join(r['reasons'])}." if r["reasons"] else ""))
        L.append("")
        L.append("| Horizonte | n | Média vs SPY | Hit | t | vs IWM |")
        L.append("|---|---|---|---|---|---|")
        for h, x in r["horizons"].items():
            L.append(f"| {h}d | {int(x.get('n') or 0):,} | {pct(x.get('mean'), 2)} | {(x.get('hit') or 0) * 100:.0f}% | "
                     f"{x.get('t') or 0:.1f} | {pct(x.get('mean_iwm'), 2)} |")
        if r["wf_thresholds"]:
            L.append("")
            L.append("Walk-forward (limiar de strength por ano): " + ", ".join(
                f"{w['year']}: ≥{w['threshold']} (n={w['test_n']})" for w in r["wf_thresholds"]))
        for title, rows, key in (("Por tipo de evento", r["by_event"], "event_type"), ("Por market cap", r["by_cap"], "cap"),
                                 ("Com / sem confluência de outra estratégia (30 dias)", r["confluence"], "confluence")):
            if rows:
                L.append("")
                L.append(f"{title}: " + "; ".join(
                    f"{x[key]} n={x['n']} {pct(x['mean'], 2)} (t {x['t'] or 0:.1f})" for x in rows))
        L.append("")
    L += ["## Por setor (todas as estratégias, 20d)", "", "| Setor | n | Média | t |", "|---|---|---|---|"]
    for x in res["by_sector"]:
        L.append(f"| {x['sector']} | {x['n']:,} | {pct(x['mean'], 2)} | {x['t'] or 0:.1f} |")
    L += ["", "## Limitações conhecidas", "",
          "- Market cap e setor são os ATUAIS (custos, bónus de small cap e materialidade dos contratos usam-nos); "
          "deslistadas sem market cap ficam com custo de 50 pb.",
          "- Contratos e 8-K só cobrem empresas com market cap atual no universo (há algum viés de sobrevivência).",
          "- 8-K: a API submissions da SEC traz as ~1 000 entregas mais recentes por empresa; nas que entregam muito, "
          "o histórico é mais curto.",
          "- 13D/13G: índices diários só têm a data (entrada na sessão seguinte).",
          "- PEAD só por reação ao 8-K 2.02 (surpresa vs estimativas precisa da FINNHUB_API_KEY); 13F entra pela data "
          "de entrega (só data → sessão seguinte), ranking de fundos calculado em cada trimestre só com o passado.",
          "- Carteira mensal é uma aproximação (cabaz equiponderado por mês de entrada, retorno a 20 sessões)."]
    return "\n".join(L) + "\n"


def tune(root: Path, meta: dict, px: pl.DataFrame) -> int:
    from radar.backtest import tuning
    sigs = pl.read_parquet(root / "signals.parquet")
    if "meta" not in sigs.columns:
        raise SystemExit("signals.parquet sem a coluna meta: corre primeiro 'run' para regenerar os sinais")
    cap = {t: m.get("cap_bucket") for t, m in meta.items()}
    stocks = {t for t, m in meta.items() if m.get("type") in ("CS", "ADRC")}
    ev = engine.event_returns(sigs.with_columns(group_key()), px, cap, horizons=tuning.HORIZONS_SEARCH)
    ev = engine.add_confluence(ev, sigs)
    paired = tuning.paired_trades(ev, px, stocks)
    paired.write_parquet(root / "paired_trades.parquet")
    pre = [tuning.evaluate_rule(paired, h) for h in tuning.HYPOTHESES]
    found, n_space = tuning.search(paired)
    # carteiras: (a) cada variante escolhida; (b) a combinação das que confirmam no teste; (c) todas as escolhidas
    split = tuning.SPLIT

    def sleeve(rule, **kw):
        sel = paired.filter(tuning.rule_expr(rule) & (pl.col("strength") >= (rule.get("min_strength") or 0)))
        return tuning.portfolio(sel, px, h=int(rule.get("h", tuning.H)), **kw)

    def pf(rules):
        """Capital dividido em partes iguais, uma por regra (cada uma com o seu tempo de detenção)."""
        out = {}
        for name, kw in (("train", {"end": split}), ("test", {"start": split}), ("all", {})):
            parts = [sleeve(r["rule"], **kw) for r in rules]
            parts = [p for p in parts if p.get("blocks")]
            if not parts:
                out[name] = {"months": 0}
                continue
            tot = sum(p["total"] for p in parts) / len(parts)
            spy_tot = parts[0]["spy_total"]
            out[name] = {"months": parts[0]["months"], "trades": sum(p["trades"] for p in parts), "total": tot,
                         "spy_total": spy_tot, "max_dd": max(p["max_dd"] for p in parts),
                         "ratio_vs_spy": (tot / spy_tot) if spy_tot > 0 else None}
        return out
    for r in found:
        r["portfolio"] = pf([r])
    confirmed = [r for r in found if r["approved"]] + [r for r in pre if r["approved"]]
    combos = {"confirmadas": pf(confirmed), "top_treino": pf(found)}
    today = datetime.now(timezone.utc).date().isoformat()
    out = root / "reports"
    md = tuning.report_md(pre, today) + search_md(found, n_space, combos)
    (out / f"tuning_{today}.md").write_text(md, encoding="utf-8")
    (out / f"tuning_{today}.json").write_text(json.dumps({"pre": pre, "search": found, "combos": combos},
                                                         default=str, indent=1), encoding="utf-8")
    (root / "approved.json").write_text(json.dumps({"generated": today, "approved": tuning.approved_rules(confirmed)},
                                                   default=str, indent=1), encoding="utf-8")
    print(md)
    return 0


def search_md(found: list[dict], n_space: int, combos: dict) -> str:
    from radar.backtest.tuning import pct
    def p(x):
        if not x or not x.get("months"):
            return "—"
        ratio = f", {x['ratio_vs_spy']:.1f}× SPY" if x.get("ratio_vs_spy") is not None else ""
        return f"{pct(x['total'], 0)} vs SPY {pct(x['spy_total'], 0)}{ratio} (DD máx. {x['max_dd'] * 100:.0f}%, {x['trades']} trades)"
    L = ["## Procura alargada", "",
         f"{n_space} variantes testadas no treino (estratégia × direção × tempo de detenção 1–60 sessões × liquidez × "
         "strength mínima × filtros). Escolhidas as 10 com maior t do retorno coberto no TREINO (o melhor horizonte de "
         "cada regra); o teste não entrou na escolha. Com tantas "
         "variantes, é de esperar que algumas pareçam boas no treino por acaso — o que conta é o teste.", "",
         "| Variante | Treino coberto (t) | Teste n | Teste coberto (t) | Teste vs aleat. | Carteira treino | Carteira teste | Confirma |",
         "|---|---|---|---|---|---|---|---|"]
    for r in found:
        tr, te, pfo = r["train"], r["test"], r["portfolio"]
        L.append(f"| `{r['id']}` | {pct(tr['hedge']['mean'])} ({tr['hedge']['t'] or 0:.1f}) | {te['hedge']['n']} | "
                 f"{pct(te['hedge']['mean'])} ({te['hedge']['t'] or 0:.1f}) | {pct(te['edge']['mean'])} | "
                 f"{p(pfo['train'])} | {p(pfo['test'])} | {'✅' if r['pass_test'] else '❌'} |")
    L += ["", "## Carteiras combinadas (retorno absoluto, líquido de custos)", "",
          "| Carteira | Treino | Teste | Total |", "|---|---|---|---|"]
    for name, c in combos.items():
        L.append(f"| {name} | {p(c['train'])} | {p(c['test'])} | {p(c['all'])} |")
    L += ["", "Objetivo pedido: retorno acumulado ≥ 2× o do SPY no mesmo período, **no teste** (2025–2026).", ""]
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    from radar.core.config import settings
    from radar.core.logging import setup_logging
    ap = argparse.ArgumentParser(prog="radar.backtest")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("snapshot")
    sub.add_parser("tune", help="hipóteses pré-registadas + procura alargada + carteiras (usa signals.parquet)")
    p = sub.add_parser("run")
    p.add_argument("--refresh", action="store_true", help="volta a descarregar o histórico")
    p.add_argument("--only", nargs="*", help="insiders contracts congress sec_8k sched_13dg volume_accumulation")
    p.add_argument("--reuse-signals", action="store_true", help="reaproveita signals.parquet (só recalcula)")
    args = ap.parse_args(argv)
    s = settings()
    setup_logging(s.secrets.all_values(), s.log_dir / "backtest.log")
    root = s.data_dir / "backtest"
    snap, cache = root / "snapshot", root / "history"
    if args.cmd == "snapshot":
        from radar.core.store import Store
        st = Store(s.db_path)
        print(data.snapshot(st, snap))
        st.close()
        return 0
    tk = data.load_tickers(snap)
    meta = data.meta_from_tickers(tk)
    from radar.sources.massive import MassiveSource
    massive = MassiveSource(s.secrets.massive_api_key, s.get("sources.massive.base_url"),
                            s.get("sources.massive.max_requests_per_minute", 300), None)
    splits = data.massive_splits(massive, cache, getattr(args, "refresh", False))
    log.info("bt_splits", n=splits.height)
    px = engine.prepare_prices(data.load_prices(snap), splits)
    if args.cmd == "tune":
        return tune(root, meta, px)
    if args.reuse_signals and (root / "signals.parquet").exists():
        sigs = pl.read_parquet(root / "signals.parquet")
    else:
        sigs = build_signals(s, snap, cache, meta, px, args.refresh, set(args.only) if args.only else None)
        sigs.write_parquet(root / "signals.parquet")
    res = evaluate(sigs, px, meta)
    today = datetime.now(timezone.utc).date().isoformat()
    out = root / "reports"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"backtest_{today}.json").write_text(json.dumps(res, default=str, indent=1), encoding="utf-8")
    md = report_md(res, today)
    (out / f"backtest_{today}.md").write_text(md, encoding="utf-8")
    approved = [{"strategy": r["strategy"], "direction": r["direction"],
                 "min_strength": (r["wf_thresholds"][-1]["threshold"] if r["wf_thresholds"] else 0)}
                for r in res["results"] if r["approved"]]
    (root / "approved.json").write_text(json.dumps({"generated": today, "approved": approved}, indent=1), encoding="utf-8")
    print(md)
    return 0
