"""Scheduler (APScheduler). Horários em Europe/Lisbon; jobs nunca correm em paralelo consigo próprios."""

from __future__ import annotations

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from radar.core.logging import get_logger

log = get_logger("scheduler")


def build_scheduler(radar) -> BlockingScheduler:
    sched = BlockingScheduler(timezone="Europe/Lisbon",
                              job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 600})
    minutes = int(radar.s.get("sources.quiver.poll_minutes", 15))
    for name in radar.modules:
        if name == "money_flow":
            continue
        sched.add_job(radar.run_module, IntervalTrigger(minutes=minutes), args=[name], id=f"module:{name}")
    if "money_flow" in radar.modules:
        mf = [  # (sub-sinal, trigger) — horas de Lisboa
            ("sched_13d_13g", IntervalTrigger(minutes=minutes)),
            ("f13f", IntervalTrigger(minutes=minutes)),
            ("volume_accumulation", CronTrigger(day_of_week="mon-fri", hour=23, minute=40)),  # depois dos preços
            ("etf_flows", CronTrigger(day_of_week="mon-fri", hour=23, minute=50)),
            ("off_exchange", CronTrigger(day_of_week="tue-sat", hour=0, minute=30)),  # ficheiro FINRA ~23:00
            ("short_interest", CronTrigger(hour=1, minute=0)),
        ]
        for sub, trig in mf:
            sched.add_job(radar.run_money_flow, trig, args=[sub], id=f"money_flow:{sub}")
        if radar.s.get("money_flow.sub_signals.f13f.fund_ranking.enabled"):
            # histórico de 13F aos bocados (partilha o limite de pedidos do Quiver) + ranking diário
            sched.add_job(radar.f13f_backfill, IntervalTrigger(minutes=minutes), id="money_flow:f13f_history")
            sched.add_job(radar.f13f_rank, CronTrigger(hour=2, minute=30), id="money_flow:fund_ranking")
    # preços do dia: Massive grouped daily fica disponível depois do fecho (21:00 Lisboa) + atraso
    sched.add_job(radar.refresh_prices_recent, CronTrigger(day_of_week="mon-fri", hour=23, minute=15),
                  id="prices:daily")
    sched.add_job(radar.health_check, IntervalTrigger(hours=1), id="health")
    log.info("scheduler_built", jobs=[j.id for j in sched.get_jobs()])
    return sched
