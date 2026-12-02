#!/usr/bin/env python
# -*- coding: utf-8 -*-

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
import signal
import sys
import time
import traceback

from tendo import singleton

from . import ambient as ambient_mod
from . import dashboard
from . import db
from . import hass
from . import io_data
from . import mqtt as mqtt_mod
from . import pidfile
from . import sensors
from .commands import CommandProcessor
from .config import config
from .notifier import Notifier
from .scheduler import TaskScheduler, default_min_tasks, default_sec_tasks
from .telemetry import TelemetryStore, update_aphorism, update_meteo
from .thermostat import TemperatureSampler, ThermostatController
from .timetable import TimetableManager
from .utils import LOG_INFO, log_stderr, log_stdout


class HompiService:
    """Orchestrates I/O, climate, ambient lighting and the control loop."""

    def __init__(
        self,
        io_status=None,
        io_system=None,
        sensor=None,
        lcd=None,
        ambient_ctrl=None,
        mqtt_client=None,
        scheduler=None,
        temp_sampler=None,
        thermostat=None,
        telemetry=None,
        timetable_mgr=None,
        notifier=None,
        command_processor=None,
    ) -> None:
        self.io_status = io_status if io_status is not None else io_data.Status()
        self.io_system = io_system if io_system is not None else io_data.SystemInfo()
        self.sensor = sensor if sensor is not None else sensors.Sensors()
        self.lcd = lcd if lcd is not None else dashboard.Dashboard()
        self.ambient_ctrl = (
            ambient_ctrl if ambient_ctrl is not None else ambient_mod.Ambient()
        )
        self.mqtt_client = (
            mqtt_client if mqtt_client is not None else mqtt_mod.MQTT(self.io_status)
        )
        self.notifier = (
            notifier if notifier is not None else Notifier(self.lcd, self.io_status)
        )
        self.temp_sampler = (
            temp_sampler if temp_sampler is not None else TemperatureSampler()
        )
        self.thermostat = (
            thermostat if thermostat is not None else ThermostatController()
        )
        self.telemetry = telemetry if telemetry is not None else TelemetryStore()
        self.timetable_mgr = (
            timetable_mgr
            if timetable_mgr is not None
            else TimetableManager(
                self.io_status, self.io_system, self.sensor, self.mqtt_client
            )
        )
        self.scheduler = (
            scheduler
            if scheduler is not None
            else TaskScheduler(
                default_sec_tasks(config.TEST_MODE),
                default_min_tasks(),
            )
        )
        self.command_processor = (
            command_processor
            if command_processor is not None
            else CommandProcessor(
                self.io_status,
                self.lcd,
                self.ambient_ctrl,
                self.notifier,
                self.log_data,
            )
        )

        self.sig_command = False
        self.is_status_changed = True
        self.is_program_changed = False
        self.sighup_refresh = True
        self._shut_down = False

    def init(self) -> None:
        """Initialize DB, signal handlers, output state, test mode, and task deadlines."""
        db.migrate()

        signal.signal(signal.SIGHUP, self._sighup_handler)
        signal.signal(signal.SIGTERM, self._sigterm_handler)

        self.telemetry.init_output()

        if config.TEST_MODE > 0:
            self.io_status.ext_temp_c = 6.0
            self.io_status.req_temp_desc = 'Economy'
            self.io_status.heating_status = 'off'
            dbmgr = db.DatabaseManager()
            row = dbmgr.query("SELECT temp_c FROM gm_temp WHERE id = 1").fetchone()
            if row:
                self.temp_sampler.temp = row[0] - config.HEATING_THRESHOLD + .05

        self.scheduler.reset()
        self.io_status.reset_message()

    def shutdown(self, announce: bool = True) -> None:
        """Clean up hardware, MQTT, DB, and PID file (idempotent)."""
        if self._shut_down:
            return
        self._shut_down = True

        if announce:
            self.log_data('stop')
            self.notifier.show_message('STOP', 'HOMPI STOP')

        self.sensor.cleanup()
        self.lcd.cleanup()
        self.ambient_ctrl.reset()
        self.io_status.set_ambient(self.ambient_ctrl)
        self.mqtt_client.cleanup()
        try:
            db.flush()
        except Exception:
            log_stderr(traceback.format_exc())
        pidfile.remove_pid(pidfile.daemon_pid_path())

    def _sighup_handler(self, signum, frame) -> None:
        log_stdout('HOMPI', 'got SIGHUP - refreshing.', LOG_INFO)
        self.sig_command = True

    def _sigterm_handler(self, signum, frame) -> None:
        log_stdout('HOMPI', 'got SIGTERM - exiting.', LOG_INFO)
        self.shutdown(announce=True)
        sys.exit(0)

    def log_data(self, event) -> None:
        self.telemetry.log_data(self.io_status, event)

    def update_lcd_content(self, change: bool = False) -> None:
        if change:
            self.lcd.change_dashboard_program(self.io_status)
        self.lcd.update_content(self.io_status, change)

    def _run_cycle(self, last_update_min: int) -> int:
        cycle_start_time = datetime.datetime.now()
        secs_elapsed = self.scheduler.elapsed_secs(cycle_start_time)
        now_today = datetime.datetime.today()
        current_time = now_today.hour * 100 + now_today.minute

        # Refresh at exact end time (once per minute)
        # TODO: fix Daylight Saving Time change
        if current_time == self.io_status.req_end_time and last_update_min != now_today.minute:
            last_update_min = now_today.minute
            self.sighup_refresh = True

        try:
            if self.scheduler.is_due('hompi_ext_refresh', secs_elapsed):
                self.sensor.hompi_slaves_refresh(self.io_status.hompi_slaves)
                self.sensor.hompi_ext_sensors_refresh(self.io_status.hompi_ext_sensors)

            if config.MODULE_METEO and self.scheduler.is_due('get_meteo', secs_elapsed):
                update_meteo(self.io_status, self.sensor, self.log_data)

            if config.MODULE_APHORISM and self.scheduler.is_due('get_aphorism', secs_elapsed):
                update_aphorism(self.io_status, self.sensor, self.log_data)

            if self.scheduler.is_due('reiterate', secs_elapsed):
                self.lcd.refresh_display(self.io_status)
                if config.MODULE_AMBIENT:
                    self.ambient_ctrl.ambient_redo()
                    self.io_status.set_ambient(self.ambient_ctrl)
                self.temp_sampler.reset_if_empty(self.io_status)

            if config.MODULE_TEMP and self.scheduler.is_due('get_temp', secs_elapsed):
                self.temp_sampler.sample(
                    self.sensor,
                    self.io_status,
                    self.scheduler.every_secs['update_io'],
                    self.scheduler.every_secs['get_temp'],
                )

            if self.scheduler.is_due('update_temp', secs_elapsed):
                self.temp_sampler.flush_to_status(self.io_status)

            if self.scheduler.is_due('update_io', secs_elapsed) or self.sighup_refresh:
                res = self.command_processor.process_pending()
                self.sig_command |= res.sig_command
                self.is_status_changed |= res.status_changed

            if self.scheduler.is_due('refresh', secs_elapsed) or self.sighup_refresh:
                self.is_program_changed |= self.timetable_mgr.refresh(current_time)
                self.scheduler.reschedule_from('refresh', secs_elapsed)

            if config.MODULE_TRV and (
                config.TRV_KEEPALIVE
                and self.scheduler.is_due('trv_keepalive', secs_elapsed)
                or self.sighup_refresh
            ):
                self.thermostat.trv_keepalive(self.io_status)

            self.is_status_changed |= self.thermostat.compute_status(
                self.io_status, self.sensor, last_temp=self.temp_sampler.temp
            )

            if (
                self.scheduler.is_due('update_io', secs_elapsed)
                or self.is_status_changed
                or self.sighup_refresh
            ):
                self.telemetry.update_output(
                    self.io_status,
                    on_change_fn=lambda: self.update_lcd_content(change=False),
                )
                if config.MODULE_TRV:
                    self.mqtt_client.update_areas()
                if config.MODULE_HASS:
                    hass.publish_status(self.io_status, self.io_system, self.ambient_ctrl)
                self.scheduler.reschedule_from('update_io', secs_elapsed)

            if (
                self.scheduler.is_min_due('log', datetime.datetime.now().minute)
                or self.sighup_refresh
            ) and self.temp_sampler.flush_for_log(self.io_status):
                self.log_data('refreshing' if self.sighup_refresh else '.')

            if self.scheduler.is_due('update_lcd_content', secs_elapsed):
                self.update_lcd_content(True)

        except (KeyboardInterrupt, SystemExit):
            self.shutdown(announce=True)
            raise
        except Exception:
            log_stderr(traceback.format_exc())
            self.log_data('EXC: {}'.format(traceback.format_exc()))
        finally:
            if self.is_program_changed:
                self.notifier.say('', say_status=True)

            self.sighup_refresh = self.is_status_changed = self.is_program_changed = False
            self.scheduler.advance(secs_elapsed, datetime.datetime.now().minute)

            if config.MODULE_AMBIENT:
                self.ambient_ctrl.update()
                self.io_status.set_ambient(self.ambient_ctrl)

            self._pace_lcd_frame(cycle_start_time)

        return last_update_min

    def _pace_lcd_frame(self, cycle_start_time: datetime.datetime) -> None:
        try:
            cycle_duration = (datetime.datetime.now() - cycle_start_time).total_seconds()
            for _ in range(4):
                if self.sig_command:
                    break
                frame_duration = self.lcd.update(self.io_status)
                if frame_duration < .25 and cycle_duration < 1:
                    time.sleep(.25 - frame_duration)
                cycle_duration += .25

            if self.sig_command:
                self.sig_command = False
                self.sighup_refresh = True
        except (KeyboardInterrupt, SystemExit):
            self.shutdown(announce=True)
            raise
        except OSError as err:
            log_stderr(traceback.format_exc())
            if err.errno == 5:
                log_stderr('LCD I/O error: trying to recover..')
                time.sleep(1)
                self.lcd.refresh_display(self.io_status, force_init=True)
            else:
                log_stderr('Generic OS error')
        except Exception:
            log_stderr(traceback.format_exc())
            log_stderr('Generic error')

    def run(self) -> None:
        """Acquire single-instance lock, initialize, and run the main control loop."""
        singleton.SingleInstance()
        pidfile.install_daemon_pidfile()
        self.init()

        self.log_data('start')
        self.notifier.show_message('HOMPI', 'HOMPI START')
        self.notifier.say('Start')

        last_update_min = -1
        while True:
            last_update_min = self._run_cycle(last_update_min)


def show_message(lcd_message, telegram_message=""):
    """Convenience helper delegating to :class:`Notifier.show_message`."""
    Notifier(dashboard.Dashboard(), io_data.Status()).show_message(
        lcd_message, telegram_message
    )


def say(message, say_status=False):
    """Convenience helper delegating to :class:`Notifier.say`."""
    Notifier(None, io_data.Status()).say(message, say_status=say_status)


def main():
    HompiService().run()


if __name__ == "__main__":
    main()
