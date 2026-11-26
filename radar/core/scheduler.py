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
        sched.add_job(radar.run_module, IntervalTrigger(minutes=minutes), args=[name], id=f"module:{name}",
                      next_run_time=None)
    # preços do dia: Massive grouped daily fica disponível depois do fecho (21:00 Lisboa) + atraso
    sched.add_job(radar.refresh_prices_recent, CronTrigger(day_of_week="mon-fri", hour=23, minute=15),
                  id="prices:daily")
    sched.add_job(radar.health_check, IntervalTrigger(hours=1), id="health")
    log.info("scheduler_built", jobs=[j.id for j in sched.get_jobs()])
    return sched
