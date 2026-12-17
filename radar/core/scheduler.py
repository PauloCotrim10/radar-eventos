"""Scheduler (APScheduler). Horários em Europe/Lisbon; jobs nunca correm em paralelo consigo próprios."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from radar.core.logging import get_logger

log = get_logger("scheduler")


def build_scheduler(radar) -> BlockingScheduler:
    sched = BlockingScheduler(timezone="Europe/Lisbon",
                              # PC a dormir/desligado: ao acordar corre 1× o que falhou nas últimas 6 h (coalesce);
                              # as ordens de paper têm tolerância curta própria (não entrar fora de horas)
                              job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 6 * 3600})
    minutes = int(radar.s.get("sources.quiver.poll_minutes", 15))
    sec_minutes = float(radar.s.get("sources.sec_edgar.poll_minutes", 2))
    fast = {"sec_8k": sec_minutes, "structural": 60}  # frequência própria (minutos)
    for name in radar.modules:
        if name in ("money_flow", "social", "altdata"):  # têm jobs próprios (recolha + deteção)
            continue
        if name == "earnings_pead":  # precisa do fecho do dia de reação: depois dos preços (23:15)
            trig = CronTrigger(day_of_week="mon-fri", hour=23, minute=45)
        else:
            trig = IntervalTrigger(minutes=fast.get(name, minutes))
        sched.add_job(radar.run_module, trig, args=[name], id=f"module:{name}")
    if getattr(radar, "sec", None) is not None and "insiders" in radar.modules:
        sched.add_job(radar.poll_sec_form4, IntervalTrigger(minutes=sec_minutes), id="sec:form4")
    if radar.s.get("sources.dod_contracts.enabled") and "contracts" in radar.modules:
        # o DoD publica por volta das 17:00 de Washington (22:00 Lisboa); RSS de 30 em 30 min chega
        sched.add_job(radar.poll_dod, IntervalTrigger(minutes=int(radar.s.get("sources.dod_contracts.poll_minutes", 30))),
                      id="dod:contracts")
    if "money_flow" in radar.modules:
        mf = [  # (sub-sinal, trigger) — horas de Lisboa
            ("sched_13d_13g", IntervalTrigger(minutes=minutes)),
            ("f13f", IntervalTrigger(minutes=minutes)),
            ("f13f_conviction", IntervalTrigger(minutes=minutes)),
            ("volume_accumulation", CronTrigger(day_of_week="mon-fri", hour=23, minute=40)),  # depois dos preços
            ("etf_flows", CronTrigger(day_of_week="mon-fri", hour=23, minute=50)),
            ("off_exchange", CronTrigger(day_of_week="tue-sat", hour=0, minute=30)),  # ficheiro FINRA ~23:00
            ("short_interest", CronTrigger(hour=1, minute=0)),
        ]
        for sub, trig in mf:
            sched.add_job(radar.run_money_flow, trig, args=[sub], id=f"money_flow:{sub}")
        if radar.s.get("money_flow.sub_signals.f13f.fund_ranking.enabled"):
            # histórico de 13F aos bocados (partilha o limite de pedidos do Quiver) + ranking diário
            # 1.ª corrida 2 min depois do arranque (reinícios do radar não devem atrasar o histórico)
            sched.add_job(radar.f13f_backfill, IntervalTrigger(minutes=minutes), id="money_flow:f13f_history",
                          next_run_time=datetime.now(sched.timezone) + timedelta(minutes=2))
            sched.add_job(radar.f13f_rank, CronTrigger(hour=2, minute=30), id="money_flow:fund_ranking")
    if "social" in radar.modules:
        # incrementais (Mastodon/Bluesky/X/Instagram) de hora a hora; diárias (Wikipedia/HN/GDELT/YouTube) às 06:10
        sched.add_job(radar.collect_social, IntervalTrigger(hours=1), args=[["mastodon", "bluesky", "instagram"]],
                      id="social:hourly")
        sched.add_job(radar.collect_social, CronTrigger(hour=6, minute=10),
                      args=[["wikipedia", "hackernews", "gdelt", "gnews", "youtube"]], id="social:daily")
        # arranque: as diárias são incrementais e baratas → correr já (apanha o que falhou com o PC desligado)
        sched.add_job(radar.collect_social, args=[["wikipedia", "hackernews", "gdelt", "gnews", "youtube"]],
                      id="social:daily_catchup", next_run_time=datetime.now(sched.timezone) + timedelta(minutes=3))
        # pagas: X 4×/dia (cada pedido traz 7 dias hora a hora; 25 palavras × 4 × 31 × $0,005 ≈ $15/mês);
        # TikTok 1×/dia (Apify). Ambas com teto mensal em config (radar/core/budget.py).
        sched.add_job(radar.collect_social, CronTrigger(hour="0,6,12,18", minute=40), args=[["x"]], id="social:x")
        sched.add_job(radar.collect_social, CronTrigger(hour=5, minute=20), args=[["tiktok"]], id="social:tiktok")
    if radar.paper_cfg().get("enabled") and radar.paper_broker is not None:
        ny = "America/New_York"  # horário de NY (as mudanças de hora nos EUA e na UE não coincidem)
        sched.add_job(radar.paper_watchlist, CronTrigger(day_of_week="mon-fri", hour=19, minute=30, timezone=ny),
                      id="paper:watchlist")       # sempre depois dos preços do dia (23:15 Lisboa = 17:15–18:15 NY)
        sched.add_job(radar.paper_enter, CronTrigger(day_of_week="mon-fri", hour=9, minute=31, timezone=ny),
                      id="paper:enter", misfire_grace_time=300)
        sched.add_job(radar.paper_exit, CronTrigger(day_of_week="mon-fri", hour=15, minute=45, timezone=ny),
                      id="paper:exit", misfire_grace_time=300)            # Alpaca: MOC antes das 15:50; eToro: fecho a mercado
        # eToro: a ordem de abertura confirma-se em segundos; reconciliar também a meio do dia apanha stops cedo
        sched.add_job(radar.paper_reconcile, CronTrigger(day_of_week="mon-fri", hour="10-15", minute=5, timezone=ny),
                      id="paper:reconcile_intraday", misfire_grace_time=300)
        sched.add_job(radar.paper_reconcile, CronTrigger(day_of_week="mon-fri", hour=16, minute=15, timezone=ny),
                      id="paper:reconcile")
    if (radar.s.get("technical.shadow", {}) or {}).get("enabled"):
        # depois dos preços do dia (23:15 Lisboa ≈ 18:15 NY) e da lista do short de gaps (19:30 NY)
        sched.add_job(radar.shadow_run, CronTrigger(day_of_week="mon-fri", hour=19, minute=45,
                                                    timezone="America/New_York"), id="shadow:run")
    # RSI semanal < 20: sexta depois dos preços do dia (23:15 Lisboa) e sábado de manhã (recupera se o PC dormiu)
    sched.add_job(radar.rsi_weekly_scan, CronTrigger(day_of_week="fri", hour=23, minute=50), id="rsi_weekly:fri")
    sched.add_job(radar.rsi_weekly_scan, CronTrigger(day_of_week="sat", hour=10, minute=0), id="rsi_weekly:sat")
    # no arranque também: arma já as ações da última semana completa (idempotente)
    sched.add_job(radar.rsi_weekly_scan, id="rsi_weekly:startup", next_run_time=datetime.now(sched.timezone) + timedelta(minutes=4))
    if radar.rsi_long_cfg().get("enabled"):   # execução na eToro DEMO (2x, stop −10%), decisão do utilizador 2026-11-29
        ny = "America/New_York"
        from radar.trading.rsi_long import CHECK_HOURS_247_UTC, CHECK_TIMES
        # ações: logo após cada barra de 4h (pré e pós-mercado incluídos, decisão 2026-11-30) e na abertura
        for tm in CHECK_TIMES:
            sched.add_job(radar.rsi_long_step, CronTrigger(day_of_week="mon-fri", hour=tm.hour, minute=tm.minute,
                                                           timezone=ny),
                          args=["check", "stock"], id=f"rsi_long:check_{tm.hour:02d}{tm.minute:02d}", misfire_grace_time=600)
        # ativos 24/7 (cripto, metais, energia, índices — velas eToro): de 4 em 4 h, todos os dias
        if radar.assets_247():
            sched.add_job(radar.rsi_long_step, CronTrigger(hour=",".join(map(str, CHECK_HOURS_247_UTC)), minute=5,
                                                           timezone="UTC"),
                          args=["check", "247"], id="rsi_long:check_247", misfire_grace_time=600)
            # semana da eToro fecha domingo 22:00 UTC → scan às 22:30 UTC; e no arranque (sem Telegram)
            sched.add_job(radar.rsi247_scan, CronTrigger(day_of_week="sun", hour=22, minute=30, timezone="UTC"),
                          id="rsi_weekly:scan_247")
            sched.add_job(radar.rsi247_scan, kwargs={"notify": False}, id="rsi_weekly:scan_247_startup",
                          next_run_time=datetime.now(sched.timezone) + timedelta(minutes=6))
        # reconciliação + break-even de hora a hora, todos os dias (posições 24/7 e stops fora de horas)
        sched.add_job(radar.rsi_long_step, CronTrigger(minute=7), args=["reconcile"], id="rsi_long:reconcile")
    if radar.tf_cfg().get("enabled"):   # seguimento de tendência (4h, risco 1%, trailing 10%), decisão 2026-12-01
        from radar.trading.trend_follow import CHECK_TIMES as TF_TIMES
        ny = "America/New_York"
        sched.add_job(radar.tf_arm, CronTrigger(day_of_week="mon-fri", hour=19, minute=55, timezone=ny), id="tf:arm")
        sched.add_job(radar.tf_arm, id="tf:arm_startup", next_run_time=datetime.now(sched.timezone) + timedelta(minutes=8))
        for tm in TF_TIMES:
            sched.add_job(radar.tf_step, CronTrigger(day_of_week="mon-fri", hour=tm.hour, minute=tm.minute, timezone=ny),
                          args=["check"], id=f"tf:check_{tm.hour:02d}{tm.minute:02d}", misfire_grace_time=600)
        sched.add_job(radar.tf_step, CronTrigger(minute=17), args=["reconcile"], id="tf:reconcile")
        if radar.assets_247():   # ouro, prata, cripto, índices… (decisão 2026-12-01): após cada vela de 4h, todos os dias
            sched.add_job(radar.tf_step, CronTrigger(hour="0,4,8,12,16,20", minute=3, timezone="UTC"),
                          args=["check_247"], id="tf:check_247", misfire_grace_time=600)
            sched.add_job(radar.tf_step, args=["check_247"], id="tf:check_247_startup",
                          next_run_time=datetime.now(sched.timezone) + timedelta(minutes=10))
    if radar.risk_cfg().get("enabled", True):   # disjuntores (drawdown/perda diária/semanal) + kill switch, 2026-12-03
        sched.add_job(radar.risk_step, CronTrigger(minute="*/15"), id="risk:step",
                      next_run_time=datetime.now(sched.timezone) + timedelta(minutes=2))
    sched.add_job(radar.demo_report, CronTrigger(day_of_week="sun", hour=18, minute=20), id="demo:report")  # Lisboa
    if radar.div_cfg().get("enabled"):   # divergência RSI 1h, só long com o SPY em ALTA (fase 0b, aprovada 2026-12-03)
        from radar.trading.divergence import CHECK_TIMES as DIV_TIMES
        ny = "America/New_York"
        for tm in DIV_TIMES:     # 9:35 (sinais da última barra de ontem) e depois de cada barra de 1h (+15 min de atraso)
            sched.add_job(radar.div_step, CronTrigger(day_of_week="mon-fri", hour=tm.hour, minute=tm.minute, timezone=ny),
                          args=["check"], id=f"div:check_{tm.hour:02d}{tm.minute:02d}", misfire_grace_time=600)
        sched.add_job(radar.div_step, CronTrigger(day_of_week="mon-fri", hour="9-15", minute="2,32", timezone=ny),
                      args=["manage"], id="div:manage", misfire_grace_time=600)   # alvo 3R, 30 sessões, reconciliação
    if radar.mom_cfg().get("enabled"):   # momentum de ações top 20 com a bússola R2 (fase 0b, aprovada 2026-12-03)
        ny = "America/New_York"
        sched.add_job(radar.mom_step, CronTrigger(day_of_week="mon-fri", hour=9, minute=40, timezone=ny),
                      args=["rebalance"], id="mom:rebalance", misfire_grace_time=3600)
        sched.add_job(radar.mom_step, CronTrigger(day_of_week="mon-fri", hour="10-16", minute=27, timezone=ny),
                      args=["reconcile"], id="mom:reconcile", misfire_grace_time=600)
    if radar.gold_cfg().get("enabled"):   # ouro: zonas + RSI 1h + ciclo + ADR, só long em ALTA (pedido 2026-12-07)
        from radar.trading.gold import CHECK_TIMES as GOLD_TIMES
        ny = "America/New_York"
        for tm in GOLD_TIMES:    # 9:35 (última barra de ontem) e depois de cada barra de 1h (+15 min de atraso da Massive)
            sched.add_job(radar.gold_step, CronTrigger(day_of_week="mon-fri", hour=tm.hour, minute=tm.minute, timezone=ny),
                          args=["check"], id=f"gold:check_{tm.hour:02d}{tm.minute:02d}", misfire_grace_time=600)
        sched.add_job(radar.gold_step, CronTrigger(day_of_week="mon-fri", minute="*/5"), args=["manage"],
                      id="gold:manage", misfire_grace_time=240)       # alvo (o ouro negoceia ~23 h), 5 sessões, reconciliação
        sched.add_job(radar.gold_step, CronTrigger(day_of_week="mon-fri", hour="9-16", minute=21, timezone=ny),
                      args=["refresh"], id="gold:refresh", misfire_grace_time=1800)   # separador 🥇 Ouro
        sched.add_job(radar.gold_step, args=["refresh"], id="gold:startup",
                      next_run_time=datetime.now(sched.timezone) + timedelta(minutes=3))
    if radar.intra_cfg().get("enabled"):   # carteira intradiária de ETFs (9 regras, pedido 2026-12-07)
        ny = "America/New_York"
        sched.add_job(radar.intra_step, CronTrigger(day_of_week="mon-fri", hour="9-15", minute="*", timezone=ny),
                      args=["step"], id="intra:step", misfire_grace_time=50, max_instances=1, coalesce=True)
        sched.add_job(radar.intra_step, CronTrigger(day_of_week="mon-fri", hour="9-16", minute="4,19,34,49", timezone=ny),
                      args=["refresh"], id="intra:refresh", misfire_grace_time=600)   # separador ⚡ Intradiário
        sched.add_job(radar.intra_step, args=["refresh"], id="intra:startup",
                      next_run_time=datetime.now(sched.timezone) + timedelta(minutes=4))
    if radar.smc_cfg().get("enabled"):   # SMC Bennett (pedido 2026-12-16): forex/ouro 24/5 + ações na sessão de NY
        sched.add_job(radar.smc_step, CronTrigger(day_of_week="mon-fri,sun", minute="1,16,31,46"), id="smc:step",
                      misfire_grace_time=300, max_instances=1, coalesce=True)   # 1 min depois de cada vela de 15 min
        sched.add_job(radar.smc_step, id="smc:startup", next_run_time=datetime.now(sched.timezone) + timedelta(minutes=5))
    if radar.div_cfg().get("enabled") or radar.mom_cfg().get("enabled"):   # separador "na calha" (2026-12-03)
        sched.add_job(radar.pipeline_step, CronTrigger(day_of_week="mon-fri", hour="9-16", minute=20,
                                                       timezone="America/New_York"),
                      id="pipeline:refresh", misfire_grace_time=1800)    # depois de cada barra de 1h (+15 min de atraso)
        sched.add_job(radar.pipeline_step, id="pipeline:startup",
                      next_run_time=datetime.now(sched.timezone) + timedelta(minutes=4))
    if radar.positions_cfg().get("enabled"):   # revisão das posições abertas com convicção 0–100 (decisão 2026-12-02)
        sched.add_job(radar.positions_review, CronTrigger(hour=16, minute=20, timezone="America/New_York"),
                      id="positions:review", misfire_grace_time=3600)            # revisão diária (conta dias e fecha)
        # 2026-12-03: de 5 em 5 min (era de 4 em 4 h) — o separador mostrava posições já fechadas durante horas
        sched.add_job(radar.positions_review, IntervalTrigger(minutes=5), kwargs={"count_day": False},
                      id="positions:refresh", misfire_grace_time=240,
                      next_run_time=datetime.now(sched.timezone) + timedelta(minutes=2))
        sched.add_job(radar.positions_breakeven, CronTrigger(minute="*/5"), id="positions:breakeven",
                      next_run_time=datetime.now(sched.timezone) + timedelta(minutes=1))   # +5% → break-even
    if radar.consol_cfg().get("enabled"):   # consolidação + ORB (eToro DEMO, trailing 10%), decisão 2026-11-29
        ny = "America/New_York"
        sched.add_job(radar.consol_arm, CronTrigger(day_of_week="mon-fri", hour=19, minute=50, timezone=ny),
                      id="consol:arm")
        sched.add_job(radar.consol_arm, id="consol:arm_startup",
                      next_run_time=datetime.now(sched.timezone) + timedelta(minutes=6))
        sched.add_job(radar.consol_step, CronTrigger(day_of_week="mon-fri", hour="9-15", minute="*", timezone=ny),
                      args=["check"], id="consol:check", misfire_grace_time=50)   # ORB vigiado a cada minuto
        sched.add_job(radar.consol_step, CronTrigger(day_of_week="mon-fri", hour="10-16", minute=12, timezone=ny),
                      args=["reconcile"], id="consol:reconcile")
    if "altdata" in radar.modules:  # App Store + patentes, uma vez por dia
        sched.add_job(radar.run_altdata, CronTrigger(hour=7, minute=5), id="module:altdata")
    # resumos (Lisboa) e export para o dashboard
    rep = radar.s.get("reports", {}) or {}
    hh, mm = (int(x) for x in str(rep.get("pre_open", "13:30")).split(":"))
    sched.add_job(radar.report, CronTrigger(day_of_week="mon-fri", hour=hh, minute=mm), args=["pre"], id="report:pre")
    hh, mm = (int(x) for x in str(rep.get("post_close", "21:30")).split(":"))
    sched.add_job(radar.report, CronTrigger(day_of_week="mon-fri", hour=hh, minute=mm), args=["post"], id="report:post")
    sched.add_job(radar.recalibrate_live, CronTrigger(day_of_week="sun", hour=17, minute=45), id="report:recalibrate")
    sched.add_job(radar.report, CronTrigger(day_of_week="sun", hour=18, minute=0), args=["weekly"], id="report:weekly")
    sched.add_job(radar.gonogo, CronTrigger(day_of_week="sun", hour=18, minute=10), id="report:gonogo")
    final_day = rep.get("gonogo_final_date")
    if final_day:
        from zoneinfo import ZoneInfo

        from apscheduler.triggers.date import DateTrigger
        lis = ZoneInfo("Europe/Lisbon")
        run_at = datetime.fromisoformat(f"{final_day}T19:00:00").replace(tzinfo=lis)
        if run_at > datetime.now(lis):
            sched.add_job(radar.gonogo, DateTrigger(run_date=f"{final_day} 19:00:00", timezone="Europe/Lisbon"),
                          kwargs={"final": True}, id="report:gonogo_final")
    sched.add_job(radar.export_dashboard, IntervalTrigger(minutes=5), id="dashboard:export",   # era 15 min (2026-12-03)
                  next_run_time=datetime.now(sched.timezone) + timedelta(minutes=3))
    # preços do dia: Massive grouped daily fica disponível depois do fecho (21:00 Lisboa) + atraso
    sched.add_job(radar.refresh_prices_recent, CronTrigger(day_of_week="mon-fri", hour=23, minute=15),
                  id="prices:daily")
    from zoneinfo import ZoneInfo as _ZI
    sched.add_job(radar.refresh_prices_recent, CronTrigger(day_of_week="mon-fri", hour=19, minute=20,
                                                           timezone=_ZI("America/New_York")),
                  id="prices:daily_retry")        # 2.ª tentativa antes da lista do Short de gaps (19:30 NY)
    sched.add_job(radar.refresh_prices_recent, id="prices:startup",
                  next_run_time=datetime.now(sched.timezone) + timedelta(minutes=2))   # recupera dias em falta
    sched.add_job(radar.health_check, IntervalTrigger(hours=1), id="health")
    from radar.core.maintenance import ensure_dashboard   # dashboard sempre em http://localhost:8501 (2026-12-02)
    root = Path(__file__).resolve().parents[2]
    sched.add_job(lambda: ensure_dashboard(root, radar.s.log_dir), IntervalTrigger(minutes=5), id="dashboard:ensure",
                  next_run_time=datetime.now(sched.timezone) + timedelta(seconds=30))
    # robustez (Dia 5): heartbeat para o vigilante externo, backup diário, limpeza de cache, avisos de jobs
    from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MISSED

    from radar.core import maintenance as mt
    mcfg = radar.s.get("maintenance", {}) or {}
    sched.add_job(lambda: mt.write_heartbeat(radar.s.data_dir / "heartbeat.json", {"jobs": len(sched.get_jobs())}),
                  IntervalTrigger(minutes=5), id="maintenance:heartbeat", next_run_time=datetime.now(sched.timezone))
    sched.add_job(lambda: mt.backup_database(radar.store, radar.s.data_dir / "backups", int(mcfg.get("backups_keep", 3))),
                  CronTrigger(hour=3, minute=30), id="maintenance:backup")
    sched.add_job(lambda: mt.prune_cache(radar.s.cache_dir, int(mcfg.get("cache_max_age_days", 180))),
                  CronTrigger(day_of_week="sun", hour=4, minute=0), id="maintenance:cache")
    sched.add_listener(mt.JobErrorNotifier(radar), EVENT_JOB_ERROR | EVENT_JOB_MISSED | EVENT_JOB_EXECUTED)
    log.info("scheduler_built", jobs=[j.id for j in sched.get_jobs()])
    return sched
