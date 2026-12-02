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
import random
import time
from typing import Optional

import dateutil.parser

from .config import config
from .utils import LOG_INFO, log_stderr, log_stdout

TEST_DELTA_EXT_INT_FACTOR = .001
TEST_DELTA_THERMO_ON_TEMP_C = .03


class TemperatureSampler:
    """Accumulates weighted temperature samples and flushes averages to status."""

    def __init__(self, initial_temp: float = 0.0) -> None:
        self.temp: float = initial_temp
        self.avg_accu: float = 0.0
        self.avg_counter: float = 0.0
        self.avg_sum: float = 0.0
        self.log_avg_accu: float = 0.0
        self.log_avg_counter: float = 0.0
        self.log_avg_sum: float = 0.0

    def sample(self, sensor, io_status, update_io_secs: float, get_temp_secs: float) -> None:
        """Read or simulate a temperature sample and accumulate weighted averages."""
        if config.TEST_MODE > 0:
            self.temp += -10 * TEST_DELTA_EXT_INT_FACTOR
            if io_status.heating_status in ('on', 'warming'):
                self.temp += TEST_DELTA_THERMO_ON_TEMP_C
                time.sleep(random.uniform(.0, .2))
        else:
            self.temp = sensor.read_temp()

        if not self.temp or self.temp > 50.0:
            log_stderr('Temp sensor error: received {}'.format(self.temp))
            return

        self.avg_counter += 1 + (.5 / update_io_secs / get_temp_secs)
        self.avg_sum += self.avg_counter
        self.avg_accu += self.temp * self.avg_counter
        self.log_avg_counter = 1
        self.log_avg_sum += self.log_avg_counter
        self.log_avg_accu += self.temp * self.log_avg_counter
        log_stdout('HOMPI', 'Get temp: {:.2f}° - Thermo: {}'.format(
            self.temp, io_status.heating_status))

    def reset_if_empty(self, io_status) -> None:
        """Reset sampling state on sensor failure when no samples were collected."""
        if config.MODULE_TEMP and self.avg_sum == 0:
            self.avg_accu = self.avg_counter = 0.0
            io_status.int_temp_c = 0.0

    def flush_to_status(self, io_status) -> None:
        """Publish the accumulated average (or main TRV area temp) to ``io_status``."""
        if config.MODULE_TEMP and self.avg_sum != 0:
            io_status.int_temp_c = round(self.avg_accu / self.avg_sum, 2)
        elif (
            config.MODULE_TRV
            and io_status.main_area_id
            and io_status.main_area_id in io_status.areas
            and io_status.areas[io_status.main_area_id]['cur_temp_c'] != 999
        ):
            io_status.int_temp_c = io_status.areas[io_status.main_area_id]['cur_temp_c']
        self.avg_accu = self.avg_counter = self.avg_sum = 0.0

    def flush_for_log(self, io_status) -> bool:
        """Update ``io_status`` with the log-window average; return True if data is ready."""
        if self.log_avg_sum <= 0:
            return False
        if config.MODULE_TEMP:
            io_status.int_temp_c = round(self.log_avg_accu / self.log_avg_sum, 2)
            if config.MODULE_TRV:
                for area in io_status.areas.values():
                    if area['mqtt_temp_name'] == '**INTERNAL**':
                        area['cur_temp_c'] = round(io_status.int_temp_c, 1)
            self.log_avg_accu = self.log_avg_counter = self.log_avg_sum = 0.0
        return True


class ThermostatController:
    """Evaluates heating demand across zones/TRVs and manages switch pulse timeouts."""

    def __init__(self, button_count: Optional[int] = None) -> None:
        count = len(config.BUTTONS) if button_count is None else button_count
        self.sig_switch_timeout = [datetime.datetime.now()] * count

    def compute_status(
        self,
        io_status,
        sensor,
        last_temp: float = 0.0,
        now: Optional[datetime.datetime] = None,
    ) -> bool:
        """Recompute heating state and switch outputs; return True if status changed."""
        current_time = now or datetime.datetime.now()
        areas_cur_temp_c = ''
        main_heating_on = slave_heating_on = area_heating_on = False
        last_change = dateutil.parser.parse(io_status.last_change)

        if io_status.short_mode_desc != 'O':
            if config.MODULE_TEMP:
                if io_status.int_temp_c:
                    if config.THERMOSTAT_MODE & 1:
                        if io_status.heating_status in ['cooling', 'off']:
                            main_heating_on = (
                                io_status.req_temp_c - io_status.int_temp_c
                                >= config.HEATING_THRESHOLD
                            )
                        else:
                            main_heating_on = io_status.int_temp_c <= io_status.req_temp_c
                else:
                    io_status.int_temp_c = 0

            for slave in io_status.hompi_slaves.values():
                areas_cur_temp_c = '{}{:.2f}°, '.format(
                    areas_cur_temp_c, slave['int_temp_c'])
                if config.THERMOSTAT_MODE & 4:
                    slave_heating_on |= slave['heating_status'] in ('warming', 'on')

            if config.MODULE_TRV:
                for area in io_status.areas.values():
                    if (
                        'last_update' in area
                        and (current_time - dateutil.parser.parse(area['last_update'])).total_seconds()
                        < config.TRV_DATA_EXPIRATION_SECS
                    ):
                        areas_cur_temp_c = '{}{:.2f}°, '.format(
                            areas_cur_temp_c, area['cur_temp_c'])
                        if config.THERMOSTAT_MODE & 2:
                            previous = area['heating_required']
                            if io_status.heating_status in ['cooling', 'off']:
                                area['heating_required'] = (
                                    area['req_temp_c'] - math.ceil(area['cur_temp_c'])
                                    >= config.HEATING_THRESHOLD
                                )
                            else:
                                area['heating_required'] = (
                                    math.ceil(area['cur_temp_c']) < area['req_temp_c']
                                )
                            area_heating_on |= area['heating_required']
                            if previous != area['heating_required']:
                                io_status.last_change = current_time.isoformat()

        if main_heating_on or slave_heating_on or area_heating_on:
            if io_status.heating_status in ['off', 'cooling']:
                io_status.last_change = current_time.isoformat()
                io_status.heating_status = 'warming'
                if config.TEST_MODE == 0:
                    sensor.set_heating(True)
            elif (
                io_status.heating_status == 'warming'
                and (current_time - last_change).total_seconds() / 60.0
                > config.THERMO_CHANGE_MINS
            ):
                io_status.last_change = current_time.isoformat()
                io_status.heating_status = 'on'
        else:
            if io_status.heating_status in ['on', 'warming']:
                io_status.last_change = current_time.isoformat()
                io_status.heating_status = 'cooling'
                if config.TEST_MODE == 0:
                    sensor.set_heating(False)
            elif (
                io_status.heating_status == 'cooling'
                and (current_time - last_change).total_seconds() / 60.0
                > config.THERMO_CHANGE_MINS
            ):
                io_status.last_change = current_time.isoformat()
                io_status.heating_status = 'off'

        for sw in range(len(config.BUTTONS)):
            if io_status.sw_sig[sw]:
                io_status.sw_sig[sw] = False
                io_status.sw_status[sw] = True
                self.sig_switch_timeout[sw] = current_time + datetime.timedelta(
                    seconds=config.BUTTON_DURATION_SECS)
                io_status.last_change = current_time.isoformat()
                sensor.set_switch(config.BUTTONS[sw][0], True)

            if io_status.sw_status[sw] and current_time >= self.sig_switch_timeout[sw]:
                io_status.sw_status[sw] = False
                io_status.last_change = current_time.isoformat()
                sensor.set_switch(config.BUTTONS[sw][0], False)

        io_status.update(current_time)
        status_changed = io_status.last_change == current_time.isoformat()
        if status_changed:
            areas_str = 'Ext: ({}) - '.format(areas_cur_temp_c[:-2]) if areas_cur_temp_c else ''
            cur_str = 'Int: {:.2f}° - '.format(last_temp) if last_temp else ''
            log_stdout('HOMPI', 'Req: {:.2f}° - {}{}Thermo changed to: {}'.format(
                io_status.req_temp_c, cur_str, areas_str, io_status.heating_status), LOG_INFO)

        return status_changed

    @staticmethod
    def trv_keepalive(io_status) -> None:
        """Mark all TRV areas as needing re-publication."""
        log_stdout('HOMPI', 'TRV keepalive')
        for area in io_status.areas.values():
            area['published'] = False
