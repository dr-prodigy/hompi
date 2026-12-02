# Copyright (C)2018-26 Maurizio Montel (dr-prodigy) <dr.prodigy.github@gmail.com>
# This file is part of hompi <https://github.com/dr-prodigy/hompi>

import datetime

from hompi.scheduler import TaskScheduler, default_min_tasks, default_sec_tasks


def test_default_tasks_respect_test_mode():
    prod = default_sec_tasks(test_mode=0)
    test = default_sec_tasks(test_mode=1)
    assert prod["get_temp"] == 20.0
    assert test["get_temp"] == 5.0
    assert prod["update_temp"] == 80.0
    assert test["update_temp"] == 20.0
    assert default_min_tasks() == {"log": 15.0}


def test_scheduler_sec_tasks_due_and_advance():
    t0 = datetime.datetime(2026, 12, 2, 10, 0, 0)
    sched = TaskScheduler({"ping": 10.0}, now=t0)

    assert sched.elapsed_secs(t0) == 0
    assert sched.is_due("ping", 0) is True

    sched.advance(0, minute=0)
    assert sched.at_secs["ping"] == 10.0
    assert sched.is_due("ping", 9) is False
    assert sched.is_due("ping", 10) is True

    # Skips missed intervals when elapsed jumps forward
    sched.advance(25, minute=0)
    assert sched.at_secs["ping"] == 30.0


def test_scheduler_reschedule_from():
    t0 = datetime.datetime(2026, 12, 2, 10, 0, 0)
    sched = TaskScheduler({"refresh": 600.0}, now=t0)
    sched.advance(0, minute=0)
    assert sched.at_secs["refresh"] == 600.0

    # Early sighup refresh at t=50s shifts next deadline to 650s
    sched.reschedule_from("refresh", 50)
    sched.advance(50, minute=0)
    assert sched.at_secs["refresh"] == 650.0


def test_scheduler_min_tasks_wrap_at_60():
    t0 = datetime.datetime(2026, 12, 2, 10, 50, 0)
    sched = TaskScheduler({}, {"log": 15.0}, now=t0)
    # ceil(50 / 15) * 15 = 60 -> wraps to 0
    assert sched.at_mins["log"] == 0
    assert sched.is_min_due("log", 0) is True
    assert sched.is_min_due("log", 50) is False

    sched.advance(0, minute=0)
    assert sched.at_mins["log"] == 15.0
