"""Linha de comandos do radar.

  python -m radar ingest [insiders|contracts|congress]   corre módulos uma vez
  python -m radar top [--n 10]                             ranking atual
  python -m radar test-alert                               mensagem de teste no Telegram (ou outbox)
  python -m radar health                                   estado das fontes
  python -m radar run                                      scheduler 24/7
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
    sub.add_parser("health")
    sub.add_parser("run")
    args = ap.parse_args(argv)

    s = settings()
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
        build_scheduler(radar).start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
