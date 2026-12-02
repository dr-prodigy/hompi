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
import time
import traceback
from typing import Callable, Optional

from . import db
from . import paths
from . import resources
from .config import config
from .utils import log_stderr, log_stdout


class TelemetryStore:
    """Persists current status output (``gm_output``) and history logs (``gm_log``)."""

    def __init__(self) -> None:
        self.current_status: str = ''

    def init_output(self, dbmgr=None) -> None:
        """Reset ``gm_output`` to a single empty row."""
        if dbmgr is None:
            dbmgr = db.DatabaseManager()
        dbmgr.query("DELETE FROM `gm_output`")
        dbmgr.query("INSERT INTO `gm_output` (`id`,`data`) VALUES (0,null)")

    def update_output(
        self,
        io_status,
        on_change_fn: Optional[Callable[[], None]] = None,
        dbmgr=None,
    ) -> bool:
        """Write ``io_status`` JSON to ``gm_output`` when changed; return True if updated."""
        if self.current_status == io_status.get_output():
            return False

        if dbmgr is None:
            dbmgr = db.DatabaseManager()

        io_status.current_image = resources.current_image(
            str(paths.resolve_under_data(config.IMAGE_PATH))
        )
        io_status.last_update = datetime.datetime.now().isoformat()
        self.current_status = io_status.get_output()
        dbmgr.query(
            "UPDATE gm_output SET data = ?, last_update = strftime('%s','now') WHERE id = 0",
            (self.current_status,),
        )
        log_stdout('HOMPI', 'New output: ' + self.current_status.replace('\n', ''))
        if on_change_fn is not None:
            on_change_fn()
        return True

    def log_data(self, io_status, event: Optional[str], dbmgr=None) -> None:
        """Append a telemetry row to ``gm_log`` when ``MODULE_DB_LOG`` is enabled."""
        if not config.MODULE_DB_LOG:
            return

        try:
            description = ''
            event_val: Optional[str]
            if not event:
                event_val = None
            else:
                if event == '.':
                    for data in io_status.hompi_slaves.values():
                        description += str(data['int_temp_c']) + ';'
                event_val = event

            if description:
                description_val: Optional[str] = description[:-1]
            elif config.TEST_MODE:
                description_val = io_status.get_output()
            else:
                description_val = None

            int_temp_c = io_status.int_temp_c
            ext_temp_c = io_status.ext_temp_c if config.MODULE_METEO else 0
            if dbmgr is None:
                dbmgr = db.DatabaseManager()
            dbmgr.query(
                """
                INSERT INTO gm_log
                (datetime, int_temp_c, ext_temp_c, req_temp_c, event, description)
                VALUES (strftime('%s','now'), ?, ?, ?, ?, ?)
                """,
                (int_temp_c, ext_temp_c, io_status.req_temp_c, event_val, description_val),
            )
            log_stdout('HOMPI', 'DB log: {}'.format(event_val))
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as exc:
            log_stderr('log_data error: {}'.format(exc))
            time.sleep(1)


def update_meteo(io_status, sensor, log_data_fn: Callable[[str], None]) -> None:
    """Fetch weather data from ``sensor`` and populate ``io_status``."""
    meteo_data = sensor.get_meteo()
    try:
        if meteo_data:
            io_status.place = io_status.weather = ''
            io_status.ext_temp_c = io_status.humidity = 0
            io_status.pressure = io_status.wind = 0.0

            io_status.place = meteo_data['name']
            if len(meteo_data['weather']) > 0:
                io_status.weather = meteo_data['weather'][0]['main']
            io_status.ext_temp_c = meteo_data['main']['temp']
            io_status.humidity = meteo_data['main']['humidity']
            io_status.pressure = meteo_data['main']['pressure']
            io_status.wind = meteo_data['wind']['speed']
    except (KeyError, ValueError):
        io_status.place = 'Error fetching meteo'
        log_stderr(traceback.format_exc())
        log_data_fn('METEOEXC: {}'.format(traceback.format_exc()))


def update_aphorism(io_status, sensor, log_data_fn: Callable[[str], None]) -> None:
    """Fetch quote of the day from ``sensor`` and populate ``io_status``."""
    aphorism_data = sensor.get_aphorism()
    try:
        if aphorism_data:
            io_status.aphorism_text = aphorism_data['quote'].strip()
            io_status.aphorism_author = aphorism_data['author'].strip()
    except Exception:
        io_status.aphorism_text = 'Error fetching aphorism'
        log_stderr(traceback.format_exc())
        log_data_fn('APHOEXC: {}'.format(traceback.format_exc()))
