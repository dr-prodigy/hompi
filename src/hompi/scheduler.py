# Copyright (C)2018-26 Maurizio Montel (dr-prodigy) <dr.prodigy.github@gmail.com>
# This file is part of hompi <https://github.com/dr-prodigy/hompi>
#
# hompi is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# hompi is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with hompi.  If not, see <http://www.gnu.org/licenses/>.

import datetime
import math
from typing import Dict, Optional


def default_sec_tasks(test_mode: int = 0) -> Dict[str, float]:
    """Return the default second-interval task schedule."""
    return {
        'hompi_ext_refresh': 61.0,
        'update_lcd_content': 11.0,
        'get_temp': 20.0 if test_mode == 0 else 5.0,
        'get_meteo': 300.0,      # 5 mins
        'get_aphorism': 3601.0,  # 60 mins
        'refresh': 600.0,        # 10 mins (multiple of get_temp)
        'trv_keepalive': 1200.0, # 20 mins
        'reiterate': 120.0,      # 2 mins
        'update_temp': 80.0 if test_mode == 0 else 20.0,
        'update_io': 10.0,
    }


def default_min_tasks() -> Dict[str, float]:
    """Return the default minute-interval task schedule."""
    return {
        'log': 15.0,
    }


class TaskScheduler:
    """Tracks periodic tasks scheduled in elapsed seconds or wall-clock minutes."""

    def __init__(
        self,
        every_secs: Dict[str, float],
        every_mins: Optional[Dict[str, float]] = None,
        now: Optional[datetime.datetime] = None,
    ) -> None:
        self.every_secs: Dict[str, float] = dict(every_secs)
        self.every_mins: Dict[str, float] = dict(every_mins or {})
        self.at_secs: Dict[str, float] = {}
        self.at_mins: Dict[str, float] = {}
        self.initial_time: datetime.datetime = now or datetime.datetime.now()
        self.reset(self.initial_time)

    def reset(self, now: Optional[datetime.datetime] = None) -> None:
        """Reset all task deadlines relative to ``now``."""
        current = now or datetime.datetime.now()
        self.initial_time = current
        for task in self.every_secs:
            self.at_secs[task] = 0
        for task, interval in self.every_mins.items():
            target = math.ceil(current.minute / interval) * interval
            while target >= 60:
                target -= 60
            self.at_mins[task] = target

    def elapsed_secs(self, now: Optional[datetime.datetime] = None) -> int:
        """Return rounded seconds elapsed since ``initial_time``."""
        current = now or datetime.datetime.now()
        return round((current - self.initial_time).total_seconds())

    def is_due(self, task: str, secs_elapsed: int) -> bool:
        """Return True when a second-interval task is due to run."""
        return secs_elapsed >= self.at_secs[task]

    def is_min_due(self, task: str, minute: int) -> bool:
        """Return True when a minute-interval task matches ``minute``."""
        return minute == self.at_mins[task]

    def reschedule_from(self, task: str, secs_elapsed: int) -> None:
        """Anchor ``task`` to ``secs_elapsed`` before the end-of-cycle advance."""
        self.at_secs[task] = secs_elapsed

    def advance(self, secs_elapsed: int, minute: int) -> None:
        """Advance due deadlines past ``secs_elapsed`` and ``minute``."""
        for task, interval in self.every_secs.items():
            while secs_elapsed >= self.at_secs[task]:
                self.at_secs[task] += interval

        for task, interval in self.every_mins.items():
            if minute == self.at_mins[task]:
                self.at_mins[task] += interval
                while self.at_mins[task] >= 60:
                    self.at_mins[task] -= 60
