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

import sys
import signal
import time
import datetime
import traceback

from .config import config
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
from .notifier import Notifier
from .scheduler import TaskScheduler, default_min_tasks, default_sec_tasks
from .telemetry import TelemetryStore, update_aphorism, update_meteo
from .thermostat import TemperatureSampler, ThermostatController
from .timetable import TimetableManager
from .utils import LOG_INFO, log_stderr, log_stdout

io_status = io_data.Status()
io_system = io_data.SystemInfo()
sensor = sensors.Sensors()
lcd = dashboard.Dashboard()
ambient_ctrl = ambient_mod.Ambient()
mqtt_client = mqtt_mod.MQTT(io_status)
notifier = Notifier(lcd, io_status)
temp_sampler = TemperatureSampler()
thermostat = ThermostatController()
telemetry = TelemetryStore()
timetable_mgr = TimetableManager(io_status, io_system, sensor, mqtt_client)

sig_command = False
is_status_changed = True
is_program_changed = False

scheduler = TaskScheduler(
    default_sec_tasks(config.TEST_MODE),
    default_min_tasks(),
)

sighup_refresh = True

def run_loop():
    global sig_command, sighup_refresh, is_status_changed, is_program_changed, lcd

    last_update_min = -1

    # will sys.exit(-1) if other instance is running
    singleton.SingleInstance()
    pidfile.install_daemon_pidfile()

    # first initializations
    init()

    # main loop
    # announce start
    log_data('start')
    show_message('HOMPI', 'HOMPI START')
    say('Start')

    while True:
        try:
            # save cycle start time
            cycle_start_time = datetime.datetime.now()
            secs_elapsed = scheduler.elapsed_secs(cycle_start_time)
            # time in the day
            current_time = datetime.datetime.today().hour * 100 + \
                datetime.datetime.today().minute

            #  refresh at EXACT end time (only once per minute)
            # TODO: fix Daylight Saving Time change
            if (current_time == io_status.req_end_time and
                last_update_min != datetime.datetime.today().minute):
                last_update_min = datetime.datetime.today().minute
                sighup_refresh = True

            # *** OPERATIONS NOT DONE ON REFRESH *** - START
            # update external hompis / sensors
            if scheduler.is_due('hompi_ext_refresh', secs_elapsed):
                sensor.hompi_slaves_refresh(io_status.hompi_slaves)
                sensor.hompi_ext_sensors_refresh(io_status.hompi_ext_sensors)

            # update I/O: meteo
            if config.MODULE_METEO and scheduler.is_due('get_meteo', secs_elapsed):
                meteo()

            # aphorism
            if config.MODULE_APHORISM and scheduler.is_due('get_aphorism', secs_elapsed):
                aphorism()

            # re-iterate things
            if scheduler.is_due('reiterate', secs_elapsed):
                # restart LCD
                lcd.refresh_display(io_status)
                # ambient color
                if config.MODULE_AMBIENT:
                    ambient_ctrl.ambient_redo()
                    io_status.set_ambient(ambient_ctrl)
                # temp sensor failure: reset temp sampling
                temp_sampler.reset_if_empty(io_status)

            # get temperature
            if config.MODULE_TEMP and scheduler.is_due('get_temp', secs_elapsed):
                get_temperature()

            # update temperature
            if scheduler.is_due('update_temp', secs_elapsed):
                temp_sampler.flush_to_status(io_status)
            # *** OPERATIONS NOT DONE ON REFRESH *** - END

            # update I/O (ack occurring here gets ambient control)
            if scheduler.is_due('update_io', secs_elapsed) or sighup_refresh:
                process_input()
                # after a sighup refresh, reschedule task forward (see below!)

            # refresh program
            if scheduler.is_due('refresh', secs_elapsed) or sighup_refresh:
                refresh_program(current_time)
                # after a sighup refresh, reschedule task forward
                scheduler.reschedule_from('refresh', secs_elapsed)

            # TRV keepalive
            if config.MODULE_TRV and (config.TRV_KEEPALIVE and scheduler.is_due('trv_keepalive', secs_elapsed) or sighup_refresh):
                trv_keepalive()

            # compute status (heating, switches, ...)
            is_status_changed |= compute_status()

            # update I/O: output, HASS and MQTT areas
            if scheduler.is_due('update_io', secs_elapsed) or is_status_changed or sighup_refresh:
                update_output()
                if config.MODULE_TRV:
                    mqtt_client.update_areas()
                if config.MODULE_HASS:
                    hass.publish_status(io_status, io_system, ambient_ctrl)
                # after a sighup refresh, reschedule task forward
                scheduler.reschedule_from('update_io', secs_elapsed)

            # log data (check task_at_mins)
            if (scheduler.is_min_due('log', datetime.datetime.now().minute) or sighup_refresh) and temp_sampler.flush_for_log(io_status):
                log_data('refreshing' if sighup_refresh else '.')

            # update LCD message (NOT ON REFRESH)
            if scheduler.is_due('update_lcd_content', secs_elapsed):
                update_lcd_content(True)

        except (KeyboardInterrupt, SystemExit):
            # cleanup sensors & LCD
            sensor.cleanup()
            lcd.cleanup()
            ambient_ctrl.reset()
            io_status.set_ambient(ambient_ctrl)
            mqtt_client.cleanup()
            raise
        except Exception:
            log_stderr(traceback.format_exc())
            log_data('EXC: {}'.format(traceback.format_exc()))
        finally:
            # program change message
            if is_program_changed:
                say('', say_status=True)

            # stop refreshing cycle, reset status and program change
            sighup_refresh = is_status_changed = is_program_changed = False

            # update scheduled tasks (skip any lost task)
            scheduler.advance(secs_elapsed, datetime.datetime.now().minute)

            if config.MODULE_AMBIENT:
                # sync ambient
                ambient_ctrl.update()
                io_status.set_ambient(ambient_ctrl)

            try:
                # update lcd screen to 1 sec approx.
                cycle_duration = (datetime.datetime.now() - cycle_start_time)\
                    .total_seconds()
                for loop in range(4):
                    # catch command "interrupt" (jump to new cycle)
                    if sig_command:
                        break
                    frame_duration = lcd.update(io_status)
                    if frame_duration < .25 and cycle_duration < 1:
                        time.sleep(.25 - frame_duration)
                    cycle_duration += .25

                if sig_command:
                    sig_command = False
                    sighup_refresh = True

            except (KeyboardInterrupt, SystemExit):
                # announce stop
                log_data('stop')
                show_message('STOP', 'HOMPI STOP')
                # cleanup sensors & LCD
                sensor.cleanup()
                lcd.cleanup()
                ambient_ctrl.reset()
                io_status.set_ambient(ambient_ctrl)
                mqtt_client.cleanup()
                db.flush()
                raise
            except OSError as err:
                log_stderr(traceback.format_exc())
                if err.errno == 5:
                    # LCD I/O error: try to refresh LCD screen
                    log_stderr('LCD I/O error: trying to recover..')
                    time.sleep(1)
                    lcd.refresh_display(io_status, force_init=True)
                else:
                    log_stderr('Generic OS error')
            except Exception:
                log_stderr(traceback.format_exc())
                log_stderr('Generic error')


# initialize DB, I/O, signal handlers, tasks, message
def init():
    # migrate DB
    db.migrate()

    # SIGHUP & SIGTERM handlers definition
    signal.signal(signal.SIGHUP, sighup_handler)
    signal.signal(signal.SIGTERM, sigterm_handler)

    # initialize output
    init_output()

    # initialize test mode
    if config.TEST_MODE > 0:
        io_status.ext_temp_c = 6.0
        io_status.req_temp_desc = 'Economy'
        io_status.heating_status = 'off'
        # initial temperature = manual
        dbmgr = db.DatabaseManager()
        row = dbmgr.query("SELECT temp_c FROM gm_temp WHERE id = 1").fetchone()
        if row:
            temp_sampler.temp = row[0] - config.HEATING_THRESHOLD + .05

    # reset scheduled tasks
    scheduler.reset()

    # reset message
    io_status.reset_message()


def meteo():
    update_meteo(io_status, sensor, log_data)


def aphorism():
    update_aphorism(io_status, sensor, log_data)


def get_temperature():
    temp_sampler.sample(
        sensor,
        io_status,
        scheduler.every_secs['update_io'],
        scheduler.every_secs['get_temp'],
    )


def compute_status():
    return thermostat.compute_status(io_status, sensor, last_temp=temp_sampler.temp)


def sighup_handler(signal, frame):
    global sig_command
    log_stdout('HOMPI', 'got SIGHUP - refreshing.', LOG_INFO)
    sig_command = True


def sigterm_handler(signal, frame):
    log_stdout('HOMPI', 'got SIGTERM - exiting.', LOG_INFO)
    log_data('stop')
    # Persist TMPFS DB before exit — must not rely on the main-loop except
    # block, which may not be active when the signal arrives.
    try:
        db.flush()
    except Exception:
        log_stderr(traceback.format_exc())
    pidfile.remove_pid(pidfile.daemon_pid_path())
    sys.exit(0)


def refresh_program(time_):
    global is_program_changed
    is_program_changed |= timetable_mgr.refresh(time_)


def trv_keepalive():
    thermostat.trv_keepalive(io_status)


def update_lcd_content(change=False):
    if change:
        lcd.change_dashboard_program(io_status)

    lcd.update_content(io_status, change)


def init_output():
    telemetry.init_output()


def update_output():
    telemetry.update_output(
        io_status,
        on_change_fn=lambda: update_lcd_content(change=False),
    )


command_processor = CommandProcessor(
    io_status, lcd, ambient_ctrl, notifier, lambda event: log_data(event)
)


def process_input():
    global sig_command, is_status_changed
    res = command_processor.process_pending()
    sig_command |= res.sig_command
    is_status_changed |= res.status_changed


def show_message(lcd_message, telegram_message=""):
    notifier.show_message(lcd_message, telegram_message)


def say(message, say_status=False):
    notifier.say(message, say_status=say_status)


def log_data(event):
    telemetry.log_data(io_status, event)




class HompiService:
    """Orchestrates I/O, climate, ambient lighting and the control loop."""

    def __init__(self):
        self.io_status = io_status
        self.io_system = io_system
        self.sensor = sensor
        self.lcd = lcd
        self.ambient_ctrl = ambient_ctrl
        self.mqtt_client = mqtt_client

    def run(self):
        run_loop()


def main():
    HompiService().run()


if __name__ == "__main__":
    main()
