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
from typing import Optional

import holidays

from . import db
from . import io_data
from .config import config
from .utils import LOG_WARN, log_stdout


def build_holiday_calendar(country: Optional[str] = None):
    """Build the holiday calendar for ``country``, defaulting to Italy."""
    code = country if country is not None else config.HOLIDAYS_COUNTRY
    try:
        if code:
            return holidays.country_holidays(code)
    except Exception:
        pass
    log_stdout("HOMPI", "WARN: config.HOLIDAYS_COUNTRY missing, defaulting to IT", LOG_WARN)
    return holidays.IT()


class TimetableManager:
    """Evaluates active heating timetable, time slot, and TRV area targets."""

    def __init__(
        self,
        io_status,
        io_system,
        sensor,
        mqtt_client,
        holiday_list=None,
    ) -> None:
        self.io_status = io_status
        self.io_system = io_system
        self.sensor = sensor
        self.mqtt_client = mqtt_client
        self.holiday_list = holiday_list if holiday_list is not None else build_holiday_calendar()

    def refresh(
        self,
        time_: int,
        now: Optional[datetime.datetime] = None,
        dbmgr=None,
    ) -> bool:
        """Load active timetable slot and TRV areas from DB; return True if program changed."""
        current = now or datetime.datetime.now()
        if dbmgr is None:
            dbmgr = db.DatabaseManager()

        program_changed = False

        row = dbmgr.query(
            """SELECT
                ttb.id, ttb.description, ttb.short_description,
                monday, tuesday, wednesday, thursday, friday, saturday, sunday,
                pre_holiday, holiday, main_area_id
            FROM gm_control AS ctl
            INNER JOIN gm_timetable AS ttb ON ttb.id = ctl.timetable_id"""
        ).fetchone()

        if self.holiday_list.get(current):
            day_type = row[11]
        elif self.holiday_list.get(current + datetime.timedelta(days=1)):
            day_type = row[10]
        else:
            day_type = row[current.weekday() + 3]

        self.io_status.main_area_id = row[12] if row[12] else 0

        if self.io_status.mode_id != row[0]:
            self.io_status.mode_id = row[0]
            self.io_status.mode_desc = self.io_status.timetable_desc = row[1]
            self.io_status.short_mode_desc = row[2].upper()[0:1]
            program_changed = True
            log_stdout('HOMPI', 'Timetable: {} ({})'.format(
                self.io_status.mode_desc, self.io_status.short_mode_desc))
            self.sensor.hompi_slaves_forward_command(
                self.io_status.hompi_slaves, 'TT={}'.format(row[0]))

        row = dbmgr.query(
            """SELECT
                tdata.orderby, tdtype.description, time_hhmm, delta_calc_mm,
                temp.description, temp_c, tdtype.id, tdata.id
            FROM gm_timetable_day_type AS tdtype
            INNER JOIN gm_timetable_type_data AS tdata
                ON tdata.day_type_id = tdtype.id
            INNER JOIN gm_temp AS temp
                ON temp.id = tdata.temp_id
            WHERE tdtype.id = ?
            AND time_hhmm <= ?
            ORDER BY orderby DESC""",
            (day_type, time_),
        ).fetchone()

        tdtypedata_id = row[7]
        if (
            self.io_status.day_type_desc != row[1]
            or self.io_status.req_temp_c != row[5]
            or self.io_status.req_start_time != row[2]
            or self.io_status.req_temp_desc != row[4]
        ):
            orderby = row[0]
            self.io_status.day_type_desc = row[1]
            self.io_status.req_temp_c = row[5]
            self.io_status.req_start_time = row[2]
            self.io_status.req_temp_desc = row[4]
            program_changed = True
            log_stdout('HOMPI', 'Day: {}({:02d}:{:02d}) - Temp({}): {:.2f}°'.format(
                row[1], current.hour, current.minute, row[4], row[5]))

            next_row = dbmgr.query(
                """SELECT
                    time_hhmm, delta_calc_mm
                FROM gm_timetable_day_type AS tdtype
                INNER JOIN gm_timetable_type_data AS tdata
                    ON tdata.day_type_id = tdtype.id
                INNER JOIN gm_temp AS temp
                    ON temp.id = tdata.temp_id
                WHERE tdtype.id = ?
                AND tdata.orderby > ?
                ORDER BY orderby""",
                (day_type, orderby),
            ).fetchone()
            self.io_status.req_end_time = next_row[0] if next_row else 0
            log_stdout('HOMPI', 'Time range: ({:02.0f}:{:02.0f}) - ({:02.0f}:{:02.0f})'.format(
                math.floor(self.io_status.req_start_time // 100),
                self.io_status.req_start_time - math.floor(self.io_status.req_start_time // 100) * 100,
                math.floor(self.io_status.req_end_time // 100),
                self.io_status.req_end_time - math.floor(self.io_status.req_end_time // 100) * 100,
            ))

        if config.MODULE_TRV:
            program_changed = self._refresh_trv_areas(
                dbmgr, tdtypedata_id, program_changed
            )

        rows = dbmgr.query("SELECT id, description, temp_c FROM gm_temp ORDER BY id")
        if rows:
            self.io_system.temperatures.clear()
            self.io_status.temperatures.clear()
            for row in rows:
                entry = dict(id=row[0], description=row[1], temp_c=row[2])
                self.io_system.temperatures.append(entry)
                self.io_status.temperatures.append(entry)

        if program_changed:
            io_data.last_program_change = current.isoformat()

        return program_changed

    def _refresh_trv_areas(self, dbmgr, tdtypedata_id: int, program_changed: bool) -> bool:
        min_req_temp_c = max_req_temp_c = self.io_status.req_temp_c
        rows = dbmgr.query(
            """SELECT DISTINCT area.id, area.area_name,
                    area.mqtt_temp_name, area.mqtt_cur_temp_c_regex, area.mqtt_req_temp_c_regex,
                    area.temp_calibration, area.mqtt_trv_name, area.mqtt_trv_publish_payload,
                    temp.temp_c, area.enabled
                FROM gm_timetable_type_data_area AS tdata_area
                INNER JOIN gm_area AS area
                    ON (area.id = tdata_area.area_id OR tdata_area.area_id IS NULL)
                INNER JOIN gm_temp AS temp
                    ON temp.id = tdata_area.temp_id
                WHERE timetable_type_data_id = ?
                AND area.enabled >= 1
                ORDER BY area.id""",
            (tdtypedata_id,),
        ).fetchall()

        for row in rows:
            registered = True
            if row[0] not in self.io_status.areas or program_changed:
                self.io_status.areas[row[0]] = {}
                registered = False
            area = self.io_status.areas[row[0]]
            area["area"] = row[1]
            area["mqtt_temp_name"] = row[2]
            area["mqtt_trv_name"] = row[6]

            # enabled: 0=disabled, 1=read-only, 2=controlled
            req_temp_c = float(row[8]) if row[9] > 1 else 0
            temp_calibration = float(row[5])
            if program_changed:
                area["manual_set"] = False
            else:
                area["manual_set"] = req_temp_c != area["req_temp_c"]
                req_temp_c = area["req_temp_c"]
                temp_calibration = area["temp_calibration"]

            area["published"] = (
                "req_temp_c" in area
                and "temp_calibration" in area
                and area["req_temp_c"] == req_temp_c
                and area["temp_calibration"] == temp_calibration
            )
            area["req_temp_c"] = req_temp_c
            area["temp_calibration"] = temp_calibration

            if "cur_temp_c" not in area:
                area["cur_temp_c"] = 999

            if not registered:
                self.mqtt_client.register(
                    row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7]
                )

            if req_temp_c == 0:
                continue
            if req_temp_c < min_req_temp_c:
                min_req_temp_c = req_temp_c
            if req_temp_c > max_req_temp_c:
                max_req_temp_c = req_temp_c

        req_area_temps = ''
        if min_req_temp_c != max_req_temp_c:
            req_area_temps = '{} / {}'.format(min_req_temp_c, max_req_temp_c)
        if req_area_temps != self.io_status.req_area_temps:
            self.io_status.req_area_temps = req_area_temps
            program_changed = True

        return program_changed
