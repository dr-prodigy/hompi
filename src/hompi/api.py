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

from flask import Blueprint
from flask import Flask
from flask import Response
from flask import render_template
from flask import request
from flask import send_file
from werkzeug import exceptions

import traceback
import json
import signal
import hashlib
import os
from pathlib import Path
import urllib.error
import urllib.request
from PIL import Image

from .config import config

from . import db
from . import io_data
from . import paths
from . import pidfile

# Public URL prefix (same for Flask debug and lighttpd/nginx → uWSGI).
API_PREFIX = '/hompi'

app = Flask(__name__)
api = Blueprint(
    'api',
    __name__,
    url_prefix=API_PREFIX,
    template_folder='templates',
)


class RestoreMountPrefixMiddleware:
    """Fold proxy mount prefix back into PATH_INFO for Blueprint routing.

    Front ends that mount at ``/hompi`` (lighttpd ``scgi.server``, nginx
    ``location /hompi``) often pass ``SCRIPT_NAME=/hompi`` and
    ``PATH_INFO=/_get_status``. Routes live under ``url_prefix=/hompi``, so
    rewrite to ``PATH_INFO=/hompi/_get_status`` and clear ``SCRIPT_NAME``.
    Standalone debug (full path already in PATH_INFO) is unchanged.
    """

    def __init__(self, wsgi_app, prefix=API_PREFIX):
        self.app = wsgi_app
        self.prefix = prefix.rstrip('/') or '/'

    def __call__(self, environ, start_response):
        script = (environ.get('SCRIPT_NAME') or '').rstrip('/')
        path = environ.get('PATH_INFO') or ''
        if script == self.prefix and not path.startswith(self.prefix):
            if not path.startswith('/'):
                path = '/' + path
            environ['PATH_INFO'] = self.prefix + path
            environ['SCRIPT_NAME'] = ''
        return self.app(environ, start_response)


app.wsgi_app = RestoreMountPrefixMiddleware(app.wsgi_app)

print('HOMPI WS')
print('========')
API_KEY = ''
try:
    # calculate API_KEY (MD5 hash), if required
    if config.API_KEY:
        m = hashlib.md5()
        m.update(config.API_KEY.encode('utf-8'))
        API_KEY = m.hexdigest().upper()
except Exception:
    pass


def _signal_server():
    """Ask the control daemon to refresh (SIGHUP via PID file)."""
    try:
        if not pidfile.signal_pidfile(pidfile.daemon_pid_path(), signal.SIGHUP):
            print('_signal_server(): hompi daemon PID file missing or stale')
    except OSError as exc:
        print('_signal_server(): {}'.format(exc))


def _check_sharedkey():
    if API_KEY:
        api_key = request.args.get('api_key', '').upper()
        if api_key == API_KEY:
            return True
        else:
            return False
    else:
        return True


def _get_remote_address(server):
    dbmgr = db.DatabaseManager()
    try:
        status = json.loads(
            dbmgr.query("SELECT data FROM gm_output").fetchone()[0])
        return status["hompi_slaves"][server]["address"]
    except Exception:
        print("_get_remote_address({}): error".format(server))
        print(traceback.format_exc())
        return None


# READER METHODS (GET)
def _local_status_json():
    """Return gm_output status JSON string from the local database."""
    dbmgr = db.DatabaseManager()
    return dbmgr.query("SELECT data FROM gm_output").fetchone()[0]


def _fetch_dashboard_status():
    """Status JSON for the dashboard: remote ``DASHBOARD_API_URL`` or local.

    Fetched server-side so the browser stays same-origin (avoids CORS
    ``Failed to fetch`` when ``DASHBOARD_API_URL`` points at another host).
    """
    base = config.DASHBOARD_API_URL
    if not base:
        return _local_status_json()

    url = '{}/_get_status'.format(base.rstrip('/'))
    if API_KEY:
        url = '{}?api_key={}'.format(url, API_KEY)
    with urllib.request.urlopen(url, timeout=5) as resp:
        body = resp.read()
    if isinstance(body, bytes):
        body = body.decode('utf-8')
    return body


def _effective_api_key():
    api_key_param = request.args.get('api_key', '')
    return (
        api_key_param
        if (API_KEY and api_key_param.upper() == API_KEY)
        else (API_KEY or '')
    )


def _with_api_key(path, effective_key):
    return '{}{}'.format(
        path,
        ('?api_key=' + effective_key) if effective_key else '',
    )


@api.route('/', methods=['GET'])
@api.route('/dashboard', methods=['GET'])
def dashboard():
    """Status dashboard UI (polls same-origin ``/_dashboard_status``)."""
    # API_KEY is already the MD5 hex (uppercase) of config.API_KEY — same
    # value clients must pass to ``_check_sharedkey``; do not re-hash here.
    # Browser always hits this instance; external URL is proxied server-side.
    effective_key = _effective_api_key()
    timetable_url = _with_api_key('{}/timetable'.format(API_PREFIX), effective_key)
    areas_url = _with_api_key('{}/areas'.format(API_PREFIX), effective_key)
    return render_template(
        'dashboard.html',
        title=config.HOMPI_ID or 'Hompi',
        status_url='{}/_dashboard_status'.format(API_PREFIX),
        api_key=API_KEY or '',
        timetable_url=timetable_url,
        areas_url=areas_url,
        refresh_ms=15000,
    )


def _build_timetable_data(timetable_id=None, dbmgr=None):
    """Build the week program matrix and metadata for a timetable.

    Args:
        timetable_id (int, optional): ID of timetable to load. If None or 0,
            loads the currently active timetable from gm_control.
        dbmgr (db.DatabaseManager, optional): Database manager instance.

    Returns:
        dict or None: Structured timetable data dictionary, or None if not found.
    """
    if dbmgr is None:
        dbmgr = db.DatabaseManager()

    try:
        cur = dbmgr.query(
            "SELECT id, description, short_description FROM gm_timetable ORDER BY id"
        )
        timetables = [
            dict((cur.description[i][0], value) for i, value in enumerate(row))
            for row in cur.fetchall()
        ]
        if not timetables:
            return None

        cur = dbmgr.query("SELECT timetable_id FROM gm_control LIMIT 1")
        row = cur.fetchone()
        active_id = row[0] if (row and row[0] is not None) else timetables[0]['id']

        target_id = timetable_id if (timetable_id and timetable_id > 0) else active_id

        cur = dbmgr.query("SELECT * FROM gm_timetable WHERE id = ?", (target_id,))
        row = cur.fetchone()
        if not row:
            return None
        col_names = [col[0] for col in cur.description]
        ttb_dict = dict((cur.description[i][0], value) for i, value in enumerate(row))

        all_days = [
            ('monday', 'Monday', 'Mon'),
            ('tuesday', 'Tuesday', 'Tue'),
            ('wednesday', 'Wednesday', 'Wed'),
            ('thursday', 'Thursday', 'Thu'),
            ('friday', 'Friday', 'Fri'),
            ('saturday', 'Saturday', 'Sat'),
            ('sunday', 'Sunday', 'Sun'),
            ('pre_holiday', 'Pre-holiday', 'Pre-hol'),
            ('holiday', 'Holiday', 'Holiday'),
        ]
        valid_days = [
            d for d in all_days
            if d[0] in col_names and ttb_dict.get(d[0]) is not None
        ]

        day_slots = {}
        unique_times = set()
        days_meta = []
        day_type_slots = {}
        for key, label, short_label in valid_days:
            dt_id = ttb_dict[key]
            if dt_id not in day_type_slots:
                dt_cur = dbmgr.query(
                    "SELECT description FROM gm_timetable_day_type WHERE id = ?",
                    (dt_id,),
                )
                dt_row = dt_cur.fetchone()
                dt_desc = dt_row[0] if dt_row else 'Type {}'.format(dt_id)
                slots_cur = dbmgr.query(
                    """
                    SELECT td.id, td.orderby, td.time_hhmm, t.id AS temp_id,
                           t.description AS temp_desc, t.temp_c
                    FROM gm_timetable_type_data td
                    JOIN gm_temp t ON td.temp_id = t.id
                    WHERE td.day_type_id = ?
                    ORDER BY td.orderby, td.time_hhmm
                    """,
                    (dt_id,),
                )
                slots = [
                    dict((slots_cur.description[i][0], val) for i, val in enumerate(r))
                    for r in slots_cur.fetchall()
                ]
                for s in slots:
                    unique_times.add(s['time_hhmm'])
                    s['areas'] = []
                    try:
                        area_cur = dbmgr.query(
                            """
                            SELECT ttda.id, ttda.area_id, a.area_name, ttda.temp_id,
                                   t.description AS temp_desc, t.temp_c
                            FROM gm_timetable_type_data_area ttda
                            JOIN gm_area a ON ttda.area_id = a.id
                            JOIN gm_temp t ON ttda.temp_id = t.id
                            WHERE ttda.timetable_type_data_id = ?
                              AND ttda.area_id IS NOT NULL
                              AND (a.enabled IS NULL OR a.enabled >= 1)
                            ORDER BY a.id
                            """,
                            (s['id'],),
                        )
                        s['areas'] = [
                            dict((area_cur.description[i][0], val) for i, val in enumerate(ar))
                            for ar in area_cur.fetchall()
                        ]
                    except Exception:
                        pass
                day_type_slots[dt_id] = (dt_desc, slots)
            else:
                dt_desc, slots = day_type_slots[dt_id]

            day_slots[key] = {
                'day_type_id': dt_id,
                'day_type_desc': dt_desc,
                'slots': slots,
            }
            days_meta.append({
                'key': key,
                'label': label,
                'short_label': short_label,
                'day_type_id': dt_id,
                'day_type_desc': dt_desc,
            })

        time_points = sorted(list(unique_times)) if unique_times else [0]
        intervals = []
        for i, t in enumerate(time_points):
            next_t = time_points[i + 1] if i + 1 < len(time_points) else 2400
            intervals.append((t, next_t))

        distinct_dt = []
        seen_dt = set()
        for d in days_meta:
            dt_id = d['day_type_id']
            if dt_id not in seen_dt:
                seen_dt.add(dt_id)
                distinct_dt.append({
                    'id': dt_id,
                    'description': d['day_type_desc'],
                    'days_using': [
                        item['label'] for item in days_meta
                        if item['day_type_id'] == dt_id
                    ],
                    'short_days_using': [
                        item['short_label'] for item in days_meta
                        if item['day_type_id'] == dt_id
                    ],
                    'day_keys_using': [
                        item['key'] for item in days_meta
                        if item['day_type_id'] == dt_id
                    ],
                })

        time_slots = []
        temps_seen = {}
        for t_start, t_end in intervals:
            t_label = '{:02d}:{:02d} - {:02d}:{:02d}'.format(
                t_start // 100, t_start % 100,
                t_end // 100, t_end % 100,
            )
            slot_row = {
                'time_start': t_start,
                'time_end': t_end,
                'time_label': t_label,
                'days': {},
                'day_types': {},
            }
            for key, _, _ in valid_days:
                slots = day_slots[key]['slots']
                active = None
                for s in slots:
                    if s['time_hhmm'] <= t_start:
                        active = s
                    else:
                        break
                if not active and slots:
                    active = slots[0]
                slot_row['days'][key] = active
                if active:
                    temps_seen[active['temp_id']] = {
                        'id': active['temp_id'],
                        'description': active['temp_desc'],
                        'temp_c': active['temp_c'],
                    }
                    for area_item in active.get('areas', []):
                        if area_item['temp_id'] not in temps_seen:
                            temps_seen[area_item['temp_id']] = {
                                'id': area_item['temp_id'],
                                'description': area_item['temp_desc'],
                                'temp_c': area_item['temp_c'],
                            }

            for dt in distinct_dt:
                dt_id = dt['id']
                slots = day_type_slots[dt_id][1]
                active = None
                for s in slots:
                    if s['time_hhmm'] <= t_start:
                        active = s
                    else:
                        break
                if not active and slots:
                    active = slots[0]
                slot_row['day_types'][str(dt_id)] = active
                if active:
                    temps_seen[active['temp_id']] = {
                        'id': active['temp_id'],
                        'description': active['temp_desc'],
                        'temp_c': active['temp_c'],
                    }
                    for area_item in active.get('areas', []):
                        if area_item['temp_id'] not in temps_seen:
                            temps_seen[area_item['temp_id']] = {
                                'id': area_item['temp_id'],
                                'description': area_item['temp_desc'],
                                'temp_c': area_item['temp_c'],
                            }

            time_slots.append(slot_row)

        return {
            'timetables': timetables,
            'active_timetable_id': active_id,
            'selected_timetable_id': target_id,
            'selected_timetable': ttb_dict,
            'days': days_meta,
            'time_slots': time_slots,
            'temp_legend': sorted(
                list(temps_seen.values()), key=lambda x: x['temp_c'], reverse=True
            ),
            'day_types': distinct_dt,
        }
    except Exception as exc:
        print("_build_timetable_data(): database error: {}".format(exc))
        return None


@api.route('/timetable', methods=['GET'])
def timetable():
    """Timetable program viewer UI."""
    effective_key = _effective_api_key()
    back_url = _with_api_key('{}/dashboard'.format(API_PREFIX), effective_key)
    return render_template(
        'timetable.html',
        title=config.HOMPI_ID or 'Hompi',
        api_key=API_KEY or '',
        back_url=back_url,
        data_url='{}/_timetable_data'.format(API_PREFIX),
    )


@api.route('/areas', methods=['GET'])
def areas():
    """Areas management UI (CRUD for ``gm_area``)."""
    effective_key = _effective_api_key()
    back_url = _with_api_key('{}/dashboard'.format(API_PREFIX), effective_key)
    api_base = (
        config.DASHBOARD_API_URL.rstrip('/')
        if config.DASHBOARD_API_URL
        else API_PREFIX
    )
    return render_template(
        'areas.html',
        title=config.HOMPI_ID or 'Hompi',
        api_key=API_KEY or '',
        back_url=back_url,
        list_url='{}/_get_list/area'.format(api_base),
        create_url='{}/_create_area'.format(api_base),
        update_url_base='{}/_update_area'.format(api_base),
        delete_url_base='{}/_delete_area'.format(api_base),
    )


@api.route('/_timetable_data', methods=['GET'])
@api.route('/_timetable_data/<int:timetable_id>', methods=['GET'])
def timetable_data(timetable_id=None):
    """JSON feed providing the complete week program matrix for a timetable."""
    if not _check_sharedkey():
        return "Forbidden", 403

    try:
        data = _build_timetable_data(timetable_id)
        if not data:
            return Response(
                json.dumps({'error': 'Timetable not found'}),
                status=404,
                mimetype='application/json',
            )
        return Response(json.dumps(data), mimetype='application/json')
    except Exception:
        print("timetable_data({}): error".format(timetable_id))
        print(traceback.format_exc())
        return "Error", 500


@api.route('/_dashboard_status', methods=['GET'])
def dashboard_status():
    """Same-origin status feed for the dashboard (proxies ``DASHBOARD_API_URL``)."""
    if not _check_sharedkey():
        return "Forbidden", 403
    try:
        return Response(_fetch_dashboard_status(), mimetype='application/json')
    except urllib.error.HTTPError as exc:
        print("dashboard_status(): remote HTTP {}".format(exc.code))
        print(traceback.format_exc())
        return "Error", 502
    except urllib.error.URLError as exc:
        print("dashboard_status(): remote unreachable: {}".format(exc))
        print(traceback.format_exc())
        return "Error", 502
    except Exception:
        print("dashboard_status(): error")
        print(traceback.format_exc())
        return "Error", 500


@api.route('/_get_system_info', methods=['GET'])
def get_system_info():
    if not _check_sharedkey():
        return "Forbidden", 403

    return io_data.SystemInfo().get_output()


@api.route('/_get_status', methods=['GET'])
def get_status():
    if not _check_sharedkey():
        return "Forbidden", 403

    try:
        return Response(_local_status_json(), mimetype='application/json')
    except Exception:
        print("get_status(): error")
        print(traceback.format_exc())
        return "Error", 500  # INTERNAL_SERVER_ERROR


@api.route('/_get_list/<data_list>', methods=['GET'])
@api.route('/_get_list/<data_list>/<key>', methods=['GET'])
def get_list(data_list, key=None):
    if not _check_sharedkey():
        return "Forbidden", 403

    list_table = {
        'timetable': 'gm_timetable',
        'daytype': 'gm_timetable_day_type',
        'temp': 'gm_temp',
        'typedata': 'gm_timetable_type_data',
        'area': 'gm_area',
    }.get(data_list, 'gm_control')

    try:

        dbmgr = db.DatabaseManager()
        if data_list == 'temp':
            if key:
                _key = int(key)
                cur = dbmgr.query("""
                    SELECT `{}`.*, `timetable_id` FROM `{}`
                    INNER JOIN `gm_timetable_temp` ON
                        `temp_id` = `gm_temp`.`id`
                    WHERE `gm_timetable_temp`.`timetable_id` = ?
                    ORDER BY `gm_temp`.`id`
                """.format(list_table, list_table), (_key,))
            else:
                cur = dbmgr.query("""
                    SELECT `{}`.*, `timetable_id` FROM `{}`
                    INNER JOIN `gm_timetable_temp` ON `temp_id` = `gm_temp`.`id`
                    ORDER BY `gm_temp`.`id`
                """.format(list_table, list_table))
        else:
            if key:
                _key = int(key)
                if data_list == 'typedata':
                    cur = dbmgr.query("""
                        SELECT * FROM {}
                        WHERE `day_type_id` = ?
                        ORDER BY `id`
                        """.format(list_table), (_key,))
                else:
                   cur = dbmgr.query("""
                        SELECT * FROM {}
                        WHERE `id` = ?
                        ORDER BY `id`
                        """.format(list_table), (_key,))
            else:
                cur = dbmgr.query(
                    "SELECT * FROM {} ORDER BY id".format(list_table))
        r = [dict((cur.description[i][0], value)
                  for i, value in enumerate(row)) for row in cur.fetchall()]
        # one = False
        # return json.dumps((r[0] if r else None) if one else r)
        return json.dumps(r)
    except Exception:
        print("get_list({},{}): error".format(data_list, key))
        print(traceback.format_exc())
        return "Error", 500  # INTERNAL_SERVER_ERROR


@api.route('/_get_temp_chart', methods=['GET'])
def get_temp_chart():
    if not _check_sharedkey():
        return "Forbidden", 403

    dbmgr = db.DatabaseManager()

    try:
        # , description
        cur = dbmgr.query(
            """
            SELECT
                datetime(datetime,'unixepoch') AS datetime,
                datetime AS datetime_epoch, int_temp_c,
            ext_temp_c, req_temp_c, description
            FROM gm_log
            WHERE event = '.'
            AND date(datetime,'unixepoch') > datetime(date('now','-7 day'))
            """
        )
        r = [dict((cur.description[i][0], value)
                  for i, value in enumerate(row)) for row in cur.fetchall()]
        # one = False
        # return json.dumps((r[0] if r else None) if one else r)
        return json.dumps(r)
    except Exception:
        print("get_temp_chart(): error")
        print(traceback.format_exc())
        return "Error", 500  # INTERNAL_SERVER_ERROR


@api.route('/_get_server_list', methods=['GET'])
def get_server_list():
    if not _check_sharedkey():
        return "Forbidden", 403

    dbmgr = db.DatabaseManager()
    try:
        status = json.loads(
            dbmgr.query("SELECT data FROM gm_output").fetchone()[0])
        return json.dumps(status["hompi_slaves"].keys())
    except Exception:
        print("get_server_list(): error")
        print(traceback.format_exc())
        return "Error", 500  # INTERNAL_SERVER_ERROR


@api.route('/_get_list2/<server>/<list>', methods=['GET'])
@api.route('/_get_list2/<server>/<list>/<key>', methods=['GET'])
def get_list2(server, list, key=None):
    if not _check_sharedkey():
        return "Forbidden", 403

    try:
        # get local list
        if server == "local":
            return get_list(list, key)

        api_key = request.args.get('api_key', '').upper()
        address = _get_remote_address(server)

        if key:
            return urllib.request.urlopen(
                "{}/hompi/_get_list/{}/{}?api_key={}".format(address,
                                                             list, key,
                                                             api_key),
                timeout=2
            ).read()
        else:
            return urllib.request.urlopen(
                "{}/hompi/_get_list/{}?api_key={}".format(address, list,
                                                          api_key),
                timeout=2
            ).read()
    except Exception:
        print("get_list2({},{},{}): error".format(server, list, key))
        print(traceback.format_exc())
        return "Error", 500  # INTERNAL_SERVER_ERROR


@api.route('/_get_image/<image_name>', methods=['GET'])
def get_image(image_name):
    if not _check_sharedkey():
        return "Forbidden", 403

    try:
        image_dir = Path(paths.resolve_under_data(config.IMAGE_PATH).parent).resolve()
        target_file = (image_dir / image_name).resolve()

        if not target_file.is_relative_to(image_dir) or target_file.name != image_name or target_file == image_dir:
            return "Forbidden", 403

        if not target_file.is_file():
            return "Not Found", 404

        thumb_dir = image_dir / 'thumbs'
        thumb_dir.mkdir(parents=True, exist_ok=True)
        thumb_filename = thumb_dir / target_file.name

        if not thumb_filename.is_file():
            try:
                image = Image.open(str(target_file))
                resample = (
                    Image.Resampling.LANCZOS
                    if hasattr(Image, 'Resampling')
                    else getattr(Image, 'ANTIALIAS', None)
                )
                image.thumbnail(config.THUMB_SIZE, resample)
                image.save(str(thumb_filename), 'JPEG')
            except Exception:
                print("get_image({}): error".format(image_name))
                print(traceback.format_exc())
                return "Error", 500  # INTERNAL_SERVER_ERROR

        return send_file(str(thumb_filename))
    except Exception:
        print("get_image({}): error".format(image_name))
        print(traceback.format_exc())
        return "Error", 500  # INTERNAL_SERVER_ERROR


# UPDATE METHODS (GET/PUT)
@api.route('/_send_command', methods=['PUT'])
@api.route('/_send_command/<command>', methods=['GET'])
def send_command(command=None):
    _data = ''
    if not _check_sharedkey():
        return "Forbidden", 403

    try:
        _command = []
        if request.method == 'PUT':
            _data = request.get_data()
        elif request.method == 'GET':
            _command = json.loads(command)
            _data = _command['data']
        else:
            return "Method not allowed", 405

        dbmgr = db.DatabaseManager()
        # insert with de-bounce
        dbmgr.query("""
            INSERT INTO `gm_input`(`data`)
            SELECT ? WHERE NOT EXISTS
            (SELECT * FROM `gm_input` WHERE `data` = ?)
            """, (_data, _data))
        _signal_server()
        return "Ok", 200
    except exceptions.UnsupportedMediaType:
        return "Unsupported Media Type", 415
    except Exception:
        print("send_command({}): error".format(command))
        print(traceback.format_exc())
        return "Error", 400  # BAD_REQUEST


@api.route('/_set_control', methods=['PUT'])
@api.route('/_set_control/<data>', methods=['GET'])
def set_control(data=None):
    if not _check_sharedkey():
        return "Forbidden", 403
    try:
        _data = None
        if request.method == 'PUT':
            _data = request.get_json()
        elif request.method == 'GET':
            _data = json.loads(data)
        else:
            return "Method not allowed", 405

        dbmgr = db.DatabaseManager()
        _id = None
        if 'timetable_id' in _data:
            _id = int(_data['timetable_id'])
        elif 'timetable_desc' in _data:
            row = dbmgr.query("SELECT id FROM gm_timetable WHERE description = ?",
                        (_data['timetable_desc'],)).fetchone()
            if row and len(row) > 0:
                _id = row[0]

        if _id:
            dbmgr.query("UPDATE gm_control SET timetable_id = ?", (_id,))
            _signal_server()
            return "Ok", 200
        else:
            return "Error", 400  # BAD_REQUEST

    except exceptions.UnsupportedMediaType:
        return "Unsupported Media Type", 415
    except Exception:
        print("set_control({}): error".format(data))
        print(traceback.format_exc())
        return "Error", 400  # BAD_REQUEST


@api.route('/_set_temp/<data>', methods=['PUT', 'GET'])
def set_temp(data):
    _id = _temp_c = 0
    if not _check_sharedkey():
        return "Forbidden", 403
    try:
        _data = []
        if request.method == 'PUT':
            _data = request.get_json()
            _id = int(data)
        elif request.method == 'GET':
            _data = json.loads(data)
            _id = int(_data['id'])
        else:
            return "Method not allowed", 405
        _temp_c = float(_data['temp_c'])

        dbmgr = db.DatabaseManager()
        dbmgr.query("""UPDATE gm_temp SET temp_c = ?
            WHERE id = ?""", (_temp_c, _id))
        _signal_server()
        return "Ok", 200
    except exceptions.UnsupportedMediaType:
        return "Unsupported Media Type", 415
    except Exception:
        print("set_temp({}): error".format(data))
        print(traceback.format_exc())
        return "Error", 400  # BAD_REQUEST


@api.route('/_set_temp2/<server>/<data>', methods=['PUT', 'GET'])
def set_temp2(server, data=None):
    if not _check_sharedkey():
        return "Forbidden", 403

    try:
        _data = []
        if request.method == 'PUT':
            _data = request.get_json()
            _data['id'] = data
        elif request.method == 'GET':
            _data = data
        else:
            return "Method not allowed", 405

        # set local temp
        if server == "local":
            return set_temp(data)

        api_key = request.args.get('api_key', '').upper()
        address = _get_remote_address(server)

        return urllib.request.urlopen(
            "{}/hompi/_set_temp/{}?api_key={}".format(address, data,
                                                      api_key), timeout=2
        ).read()
        return "Ok", 200
    except exceptions.UnsupportedMediaType:
        return "Unsupported Media Type", 415
    except Exception:
        print("set_temp2({},{}): error".format(server, data))
        print(traceback.format_exc())
        return "Error", 400  # BAD_REQUEST


# TO DO
@api.route('/_set_timetable/<data_json>')
def set_timetable(data_json):
    if not _check_sharedkey():
        return "Forbidden", 403

    try:
        days = ['monday','tuesday','wednesday','thursday',
                'friday','saturday','sunday','pre_holiday',
                'holiday']
        _data = json.loads(data_json)
        _id = int(_data['id'])
        _day_type_id = int(_data['day_type_id'])

        dbmgr = db.DatabaseManager()
        if _data['day'] in days:
            dbmgr.query("""UPDATE gm_timetable
                SET {} = ?
                WHERE id = ?
                """.format(_data['day']),
                        (_day_type_id, _id))
        else:
            return "Error", 400  # BAD_REQUEST
    except Exception:
        print("set_timetable_data({}): error".format(data_json))
        print(traceback.format_exc())
        return "Error", 400  # BAD_REQUEST
    return "Ok"


@api.route('/_set_timetable_data/<data_json>')
def set_timetable_data(data_json):
    if not _check_sharedkey():
        return "Forbidden", 403

    try:
        _data = json.loads(data_json)
        dbmgr = db.DatabaseManager()
        first = True
        for _tt_item in _data:
            _orderby = int(_tt_item['orderby'])
            _temp_id = int(_tt_item['temp_id'])
            _time_hhmm = int(_tt_item['time_hhmm'])
            _day_type_id = int(_tt_item['day_type_id'])
            if first:
                first = False
                dbmgr.query("""DELETE FROM gm_timetable_type_data
                    WHERE day_type_id = ?""", (_tt_item['day_type_id'],))
            dbmgr.query("""INSERT INTO gm_timetable_type_data
                (orderby, temp_id, time_hhmm, day_type_id)
                VALUES(?,?,?,?)""",
                    (_orderby, _temp_id,
                     _time_hhmm, _day_type_id))
        _signal_server()
    except Exception:
        print("set_timetable_data({}): error".format(data_json))
        print(traceback.format_exc())
        return "Error", 400  # BAD_REQUEST
    return "Ok"


@api.route('/_refresh', methods=['GET'])
def refresh():
    try:
        if not _check_sharedkey():
            return "Forbidden", 403
        _signal_server()
    except Exception:
        print("_refresh(): error")
        print(traceback.format_exc())
        return "Error", 400  # BAD_REQUEST
    return "Ok"


_AREA_REQUIRED_STR_FIELDS = (
    'area_name',
    'mqtt_temp_name',
    'mqtt_cur_temp_c_regex',
)
_AREA_OPTIONAL_STR_FIELDS = (
    'mqtt_req_temp_c_regex',
    'mqtt_trv_name',
    'mqtt_trv_publish_payload',
)
_AREA_ALL_FIELDS = (
    'area_name',
    'mqtt_temp_name',
    'mqtt_cur_temp_c_regex',
    'mqtt_req_temp_c_regex',
    'temp_calibration',
    'mqtt_trv_name',
    'mqtt_trv_publish_payload',
    'enabled',
)


def _json_response(payload, status=200):
    return Response(
        json.dumps(payload),
        status=status,
        mimetype='application/json',
    )


def _fetch_area(dbmgr, area_id):
    cur = dbmgr.query(
        """
        SELECT id, area_name, mqtt_temp_name, mqtt_cur_temp_c_regex,
               mqtt_req_temp_c_regex, temp_calibration, mqtt_trv_name,
               mqtt_trv_publish_payload, enabled
        FROM gm_area
        WHERE id = ?
        """,
        (area_id,),
    )
    row = cur.fetchone()
    if not row:
        return None
    return dict((cur.description[i][0], val) for i, val in enumerate(row))


def _validate_area_payload(data, partial=False):
    if not isinstance(data, dict):
        raise ValueError('Request body must be a JSON object')

    validated = {}
    for field in _AREA_REQUIRED_STR_FIELDS:
        if field in data:
            val = data[field]
            if not isinstance(val, str) or not val.strip():
                raise ValueError(
                    'Field {} must be a non-empty string'.format(field)
                )
            validated[field] = val
        elif not partial:
            raise ValueError('Missing required field: {}'.format(field))

    for field in _AREA_OPTIONAL_STR_FIELDS:
        if field in data:
            val = data[field]
            if val is not None and not isinstance(val, str):
                raise ValueError(
                    'Field {} must be a string or null'.format(field)
                )
            validated[field] = val
        elif not partial:
            validated[field] = None

    if 'temp_calibration' in data:
        val = data['temp_calibration']
        if isinstance(val, bool) or not isinstance(val, int):
            raise ValueError('Field temp_calibration must be an integer')
        validated['temp_calibration'] = val
    elif not partial:
        validated['temp_calibration'] = 0

    if 'enabled' in data:
        val = data['enabled']
        if isinstance(val, bool):
            validated['enabled'] = 1 if val else 0
        elif isinstance(val, int) and val in (0, 1, 2):
            validated['enabled'] = val
        else:
            raise ValueError('Field enabled must be 0, 1, 2, or boolean')
    elif not partial:
        validated['enabled'] = 1

    if partial and not validated:
        raise ValueError('No valid fields to update')

    return validated


@api.route('/_create_area', methods=['POST', 'PUT'])
def create_area():
    """Create a new area in ``gm_area``."""
    if not _check_sharedkey():
        return "Forbidden", 403

    try:
        data = _validate_area_payload(request.get_json(), partial=False)
        dbmgr = db.DatabaseManager()
        cols = ', '.join(
            '`{}`'.format(f) for f in _AREA_ALL_FIELDS
        )
        placeholders = ', '.join('?' for _ in _AREA_ALL_FIELDS)
        values = [data[f] for f in _AREA_ALL_FIELDS]
        cur = dbmgr.query(
            'INSERT INTO `gm_area` ({}) VALUES ({})'.format(
                cols, placeholders
            ),
            values,
        )
        created = _fetch_area(dbmgr, cur.lastrowid)
        _signal_server()
        return _json_response(created, status=201)
    except exceptions.UnsupportedMediaType:
        return "Unsupported Media Type", 415
    except (exceptions.BadRequest, ValueError) as exc:
        return _json_response({'error': str(exc)}, status=400)
    except Exception:
        print("create_area(): error")
        print(traceback.format_exc())
        return "Error", 500


@api.route('/_update_area/<int:area_id>', methods=['PUT', 'POST'])
def update_area(area_id):
    """Update an existing area in ``gm_area``."""
    if not _check_sharedkey():
        return "Forbidden", 403

    try:
        dbmgr = db.DatabaseManager()
        if _fetch_area(dbmgr, area_id) is None:
            return _json_response({'error': 'Area not found'}, status=404)

        data = _validate_area_payload(request.get_json(), partial=True)
        fields = [f for f in _AREA_ALL_FIELDS if f in data]
        assignments = ', '.join('`{}` = ?'.format(f) for f in fields)
        values = [data[f] for f in fields] + [area_id]
        dbmgr.query(
            'UPDATE `gm_area` SET {} WHERE `id` = ?'.format(assignments),
            values,
        )
        updated = _fetch_area(dbmgr, area_id)
        _signal_server()
        return _json_response(updated, status=200)
    except exceptions.UnsupportedMediaType:
        return "Unsupported Media Type", 415
    except (exceptions.BadRequest, ValueError) as exc:
        return _json_response({'error': str(exc)}, status=400)
    except Exception:
        print("update_area({}): error".format(area_id))
        print(traceback.format_exc())
        return "Error", 500


@api.route('/_delete_area/<int:area_id>', methods=['DELETE', 'POST'])
def delete_area(area_id):
    """Delete an existing area from ``gm_area``."""
    if not _check_sharedkey():
        return "Forbidden", 403

    try:
        dbmgr = db.DatabaseManager()
        if _fetch_area(dbmgr, area_id) is None:
            return _json_response({'error': 'Area not found'}, status=404)

        try:
            dbmgr.cur.execute(
                "UPDATE `gm_control` SET `main_area_id` = NULL"
                " WHERE `main_area_id` = ?",
                (area_id,),
            )
            dbmgr.cur.execute(
                "DELETE FROM `gm_timetable_type_data_area`"
                " WHERE `area_id` = ?",
                (area_id,),
            )
            dbmgr.cur.execute(
                "DELETE FROM `gm_area` WHERE `id` = ?",
                (area_id,),
            )
            dbmgr.conn.commit()
        except Exception:
            dbmgr.conn.rollback()
            raise

        _signal_server()
        return _json_response({'deleted': area_id}, status=200)
    except Exception:
        print("delete_area({}): error".format(area_id))
        print(traceback.format_exc())
        return "Error", 500


@api.after_request
def _add_cors_headers(response):
    """Allow cross-origin browser requests (e.g. remote DASHBOARD_API_URL)."""
    response.headers.setdefault('Access-Control-Allow-Origin', '*')
    response.headers.setdefault(
        'Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS'
    )
    response.headers.setdefault(
        'Access-Control-Allow-Headers', 'Content-Type'
    )
    return response


app.register_blueprint(api)


def main():
    """Console entry point for ``hompi-api`` / ``python -m hompi.api``."""
    app.run(host='127.0.0.1', debug=True)


if __name__ == "__main__":
    main()
