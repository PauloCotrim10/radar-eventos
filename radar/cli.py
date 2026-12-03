"""Linha de comandos do radar.

  python -m radar ingest [insiders|contracts|congress]   corre módulos uma vez
  python -m radar top [--n 10]                             ranking atual
  python -m radar test-alert                               mensagem de teste no Telegram (ou outbox)
  python -m radar funds [--backfill N] [--rank] [--n 15]   ranking de fundos 13F por alpha histórico
  python -m radar health                                   estado das fontes
  python -m radar run                                      scheduler 24/7
  python -m radar killswitch on|off|status [--close-all]   kill switch manual (sem entradas novas)
"""

from __future__ import annotations

import argparse
import sys

from radar.core.config import settings
from radar.core.logging import setup_logging


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="radar")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ingest"); p.add_argument("modules", nargs="*")
    p = sub.add_parser("top"); p.add_argument("--n", type=int, default=10)
    sub.add_parser("test-alert")
    p = sub.add_parser("moneyflow", help="corre o módulo J e mostra a secção Money flow")
    p.add_argument("subs", nargs="*"); p.add_argument("--send", action="store_true")
    p = sub.add_parser("rescore"); p.add_argument("--hours", type=float, default=None)
    p.add_argument("--digest", action="store_true", help="uma só mensagem-resumo em vez de alertas individuais")
    p = sub.add_parser("funds", help="ranking de fundos 13F por alpha histórico")
    p.add_argument("--backfill", type=int, default=0, metavar="PAGINAS", help="descarrega N páginas de histórico")
    p.add_argument("--rank", action="store_true", help="recalcula o ranking"); p.add_argument("--n", type=int, default=15)
    p = sub.add_parser("report", help="resumo pre | post | weekly (mostra; --send envia para o Telegram)")
    p.add_argument("kind", choices=["pre", "post", "weekly"]); p.add_argument("--send", action="store_true")
    sub.add_parser("export-dashboard", help="exporta os parquets do dashboard")
    p = sub.add_parser("demo-report", help="relatório demo vs backtest da fase 0b (--send envia para o Telegram)")
    p.add_argument("--send", action="store_true")
    sub.add_parser("health")
    sub.add_parser("run")
    p = sub.add_parser("killswitch", help="kill switch manual: on | off | status (não usa a base; funciona com a tarefa a correr)")
    p.add_argument("action", choices=["on", "off", "status"])
    p.add_argument("--close-all", action="store_true", help="com 'on': fecha também todas as posições da conta DEMO")
    args = ap.parse_args(argv)

    s = settings()
    if args.cmd == "killswitch":
        from radar.trading import risk_guard as rg
        if args.action == "on":
            print(f"KILL SWITCH LIGADO: {rg.kill_on(s.data_dir, args.close_all)} — sem entradas novas"
                  + (" e fecho de todas as posições no próximo passo (≤ 15 min)" if args.close_all else ""))
        elif args.action == "off":
            print("kill switch desligado" if rg.kill_off(s.data_dir) else "kill switch já estava desligado")
        else:
            print(rg.kill_status(s.data_dir) or "desligado")
        return 0
    setup_logging(s.secrets.all_values(), s.log_dir / "radar.log")
    from radar.app import Radar
    radar = Radar(s)

    if args.cmd == "ingest":
        names = args.modules or list(radar.modules)
        for n in names:
            print(f"{n}: {radar.run_module(n)} sinais")
    elif args.cmd == "top":
        for i, ts in enumerate(radar.top(args.n), 1):
            m = radar.meta.get(ts.ticker, {})
            print(f"{i:>2}. {ts.ticker:<6} {ts.score:>5.1f} {ts.direction.value:<5} "
                  f"{m.get('cap_bucket') or '-':<6} {ts.components}")
    elif args.cmd == "moneyflow":
        mod = radar.modules.get("money_flow")
        for sub in (args.subs or (list(mod.SUBS) if mod else [])):
            print(f"money_flow:{sub}: {radar.run_money_flow(sub)} sinais")
        text = radar.money_flow_summary()
        print(text)
        if args.send:
            radar.send_system(text)
    elif args.cmd == "funds":
        if args.backfill:
            print(radar.f13f_backfill(args.backfill))
        if args.rank:
            print(f"{radar.f13f_rank()} fundos no ranking")
        st = radar.store.one("SELECT count(*), min(day), max(day), sum(pages) FROM f13f_days")
        nb = radar.store.one("SELECT count(*), count(DISTINCT fund) FROM f13f_buys")
        print(f"histórico: {st[0]} dias ({st[1]} → {st[2]}, {st[3] or 0} páginas); {nb[0]} compras de {nb[1]} fundos")
        rk = radar.store.query("SELECT rank, fund, n_buys, n_periods, alpha_60, alpha_90, hit_90, weight "
                               "FROM fund_alpha ORDER BY rank LIMIT ?", [args.n])
        for r in rk.iter_rows(named=True):
            print(f"{r['rank']:>3}. {r['fund'][:40]:<40} n={r['n_buys']:>4} q={r['n_periods']:>2} "
                  f"a60={(r['alpha_60'] or 0) * 100:+6.1f}% a90={r['alpha_90'] * 100:+6.1f}% "
                  f"hit={r['hit_90'] * 100:4.0f}% peso={r['weight']:.2f}")
    elif args.cmd == "report":
        print(radar.report(args.kind, send=args.send))
    elif args.cmd == "demo-report":
        print(radar.demo_report(send=args.send))
    elif args.cmd == "export-dashboard":
        print(radar.export_dashboard())
    elif args.cmd == "rescore":
        print(f"{radar.rescore_recent(args.hours, digest=args.digest)} tickers pontuados")
    elif args.cmd == "test-alert":
        ok = radar.send_system("✅ <b>Radar de Eventos</b>: alerta de teste. Ligação ao Telegram a funcionar.")
        print("enviado para o Telegram" if ok else f"sem token: escrito em {radar.notifier.outbox}")
    elif args.cmd == "health":
        print(radar.store.query("SELECT * FROM source_health"))
        radar.health_check()
    elif args.cmd == "run":
        from radar.core.scheduler import build_scheduler
        radar.send_system("🟢 <b>Radar de Eventos</b> iniciado: módulos " + ", ".join(radar.modules)
                          + f" a cada {s.get('sources.quiver.poll_minutes', 15)} min.")
        radar.run_all()
        radar.start_firehose()
        build_scheduler(radar).start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
