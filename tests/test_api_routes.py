# Copyright (C)2018-26 Maurizio Montel (dr-prodigy) <dr.prodigy.github@gmail.com>
# This file is part of hompi <https://github.com/dr-prodigy/hompi>

import os

try:
    import pytest
except ImportError:
    pytest = None

from hompi.api import API_PREFIX, app


def _ensure_api_test_database_fn():
    """Ensure database schema is ready for API route tests."""
    import caribou
    from hompi import db, paths

    persistent = paths.db_file("hompi.sqlite")
    os.makedirs(persistent.parent, exist_ok=True)
    caribou.upgrade(str(persistent), str(paths.migrations_dir()))
    if getattr(db.config, "TMPFS_ENABLE", False):
        tmp_db = db._tmpfs_db_path()
        os.makedirs(os.path.dirname(tmp_db) or ".", exist_ok=True)
        caribou.upgrade(str(tmp_db), str(paths.migrations_dir()))


_ensure_api_test_database_fn()

if pytest is not None:
    @pytest.fixture(scope="module", autouse=True)
    def _ensure_api_test_database():
        _ensure_api_test_database_fn()


def test_routes_use_hompi_prefix():
    rules = {rule.rule for rule in app.url_map.iter_rules()}
    assert '{}/_get_status'.format(API_PREFIX) in rules
    assert '/_get_status' not in rules
    assert '{}/dashboard'.format(API_PREFIX) in rules
    assert '{}/_dashboard_status'.format(API_PREFIX) in rules
    assert '{}/'.format(API_PREFIX) in rules
    assert '{}/timetable'.format(API_PREFIX) in rules
    assert '{}/_timetable_data'.format(API_PREFIX) in rules
    assert '{}/_timetable_data/<int:timetable_id>'.format(API_PREFIX) in rules


def test_full_path_matches_like_flask_debug(monkeypatch):
    from hompi import api as api_mod

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    client = app.test_client()
    # No DB required for auth-gate on refresh when API_KEY unset
    rv = client.get('{}/_refresh'.format(API_PREFIX))
    assert rv.status_code == 200
    assert rv.data == b'Ok'


def test_stripped_mount_matches_like_lighttpd(monkeypatch):
    """Proxy mounts /hompi: SCRIPT_NAME=/hompi, PATH_INFO=/_refresh."""
    from hompi import api as api_mod

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    client = app.test_client()
    rv = client.get(
        '/_refresh',
        environ_overrides={
            'SCRIPT_NAME': API_PREFIX,
            'PATH_INFO': '/_refresh',
        },
    )
    assert rv.status_code == 200
    assert rv.data == b'Ok'


def test_dashboard_page_renders(monkeypatch):
    from hompi import api as api_mod
    from hompi.config import config

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    monkeypatch.setattr(config, 'DASHBOARD_API_URL', None)
    client = app.test_client()
    rv = client.get('{}/dashboard'.format(API_PREFIX))
    assert rv.status_code == 200
    assert b'text/html' in rv.content_type.encode()
    # Browser always uses same-origin proxy (never embeds external host)
    assert b'/_dashboard_status' in rv.data
    assert b'api_key' in rv.data
    assert b'Hompi status' in rv.data


def test_dashboard_embeds_md5_api_key(monkeypatch):
    """Dashboard must inject the MD5 hash (not the raw config secret)."""
    import hashlib

    from hompi import api as api_mod

    secret = 'change-me'
    digest = hashlib.md5(secret.encode('utf-8')).hexdigest().upper()
    monkeypatch.setattr(api_mod, 'API_KEY', digest)

    client = app.test_client()
    rv = client.get('{}/dashboard'.format(API_PREFIX))
    assert rv.status_code == 200
    assert digest.encode() in rv.data
    assert secret.encode() not in rv.data
    # Auth accepts the same hash the dashboard embeds
    assert api_mod._check_sharedkey is not None
    with app.test_request_context(
            '{}/_refresh?api_key={}'.format(API_PREFIX, digest)):
        assert api_mod._check_sharedkey() is True


def test_dashboard_status_proxies_external_api(monkeypatch):
    """DASHBOARD_API_URL is fetched server-side with the MD5 api_key."""
    from hompi import api as api_mod
    from hompi.config import config

    remote_body = (
        '{"id": "remote", "mode_desc": "Manual",'
        ' "temperatures": [{"id": 3, "description": "Comfort", "temp_c": 21.0}]}'
    )
    captured = {}

    class FakeResp:
        def read(self):
            return remote_body.encode('utf-8')

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(url, timeout=None):
        captured['url'] = url
        captured['timeout'] = timeout
        return FakeResp()

    monkeypatch.setattr(config, 'DASHBOARD_API_URL',
                        'http://192.168.1.10:5000/hompi/')
    monkeypatch.setattr(api_mod, 'API_KEY', 'ABCD1234')
    monkeypatch.setattr(api_mod.urllib.request, 'urlopen', fake_urlopen)

    assert api_mod._fetch_dashboard_status() == remote_body
    assert captured['url'] == (
        'http://192.168.1.10:5000/hompi/_get_status?api_key=ABCD1234')

    client = app.test_client()
    rv = client.get('{}/_dashboard_status?api_key=ABCD1234'.format(API_PREFIX))
    assert rv.status_code == 200
    assert b'"id": "remote"' in rv.data or b'"id":"remote"' in rv.data
    assert b'Comfort' in rv.data


def test_dashboard_page_does_not_embed_external_host(monkeypatch):
    from hompi import api as api_mod
    from hompi.config import config

    monkeypatch.setattr(
        config, 'DASHBOARD_API_URL', 'http://192.168.1.10:5000/hompi')
    monkeypatch.setattr(api_mod, 'API_KEY', '')
    client = app.test_client()
    rv = client.get('{}/dashboard'.format(API_PREFIX))
    assert rv.status_code == 200
    assert b'192.168.1.10' not in rv.data
    assert b'/_dashboard_status' in rv.data


def test_get_image_creates_thumbnail(tmp_path, monkeypatch):
    from PIL import Image
    from hompi import api as api_mod
    from hompi.config import config

    monkeypatch.setattr(api_mod, 'API_KEY', '')

    img_dir = tmp_path / "images"
    img_dir.mkdir(parents=True)
    (img_dir / "thumbs").mkdir(parents=True)

    img_path = img_dir / "sample.jpg"
    im = Image.new("RGB", (200, 200), color="red")
    im.save(str(img_path), "JPEG")

    monkeypatch.setattr(config, 'IMAGE_PATH', str(img_dir / '*.jpg'))
    monkeypatch.setattr(config, 'THUMB_SIZE', (50, 50))

    client = app.test_client()
    rv = client.get(f'{API_PREFIX}/_get_image/sample.jpg')
    assert rv.status_code == 200

    thumb_path = img_dir / "thumbs" / "sample.jpg"
    assert thumb_path.is_file()
    with Image.open(str(thumb_path)) as thumb:
        assert thumb.size[0] <= 50 and thumb.size[1] <= 50


def test_get_image_not_found(tmp_path, monkeypatch):
    from hompi import api as api_mod
    from hompi.config import config

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    img_dir = tmp_path / "images"
    img_dir.mkdir(parents=True)
    monkeypatch.setattr(config, 'IMAGE_PATH', str(img_dir / '*.jpg'))

    client = app.test_client()
    rv = client.get(f'{API_PREFIX}/_get_image/nonexistent.jpg')
    assert rv.status_code == 404


def test_get_image_rejects_path_traversal(tmp_path, monkeypatch):
    from hompi import api as api_mod
    from hompi.config import config

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    img_dir = tmp_path / "images"
    img_dir.mkdir(parents=True)
    monkeypatch.setattr(config, 'IMAGE_PATH', str(img_dir / '*.jpg'))

    client = app.test_client()
    rv = client.get(f'{API_PREFIX}/_get_image/..%2fsecret.txt')
    assert rv.status_code in (400, 403, 404)


def test_dashboard_page_has_timetable_link(monkeypatch):
    from hompi import api as api_mod
    from hompi.config import config

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    monkeypatch.setattr(config, 'DASHBOARD_API_URL', None)
    client = app.test_client()
    rv = client.get(f'{API_PREFIX}/dashboard')
    assert rv.status_code == 200
    assert f'{API_PREFIX}/timetable'.encode() in rv.data
    assert b'Timetables' in rv.data


def test_timetable_page_renders(monkeypatch):
    from hompi import api as api_mod

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    client = app.test_client()
    rv = client.get(f'{API_PREFIX}/timetable')
    assert rv.status_code == 200
    assert b'text/html' in rv.content_type.encode()
    assert b'Timetables' in rv.data
    assert f'{API_PREFIX}/dashboard'.encode() in rv.data
    assert b'Back to Dashboard' in rv.data
    assert b'&larr;' not in rv.data
    assert b'Schedule:' not in rv.data
    assert b'Days on columns, time slots on rows' not in rv.data
    assert f'{API_PREFIX}/_timetable_data'.encode() in rv.data
    assert b'timetable-select' in rv.data
    assert b'program-table' in rv.data
    assert b'active-badge' in rv.data
    assert b'day-pill' in rv.data
    assert b'day-header-days' in rv.data
    assert b'area-badge' in rv.data
    assert b'cell-content' in rv.data
    assert b'has-areas' in rv.data
    assert b'daytypes-section' not in rv.data
    assert b'Day Programs Breakdown' not in rv.data


def test_timetable_page_back_link_preserves_api_key(monkeypatch):
    import hashlib
    from hompi import api as api_mod

    secret = 'secret-test'
    digest = hashlib.md5(secret.encode('utf-8')).hexdigest().upper()
    monkeypatch.setattr(api_mod, 'API_KEY', digest)

    client = app.test_client()
    rv = client.get(f'{API_PREFIX}/timetable?api_key={digest}')
    assert rv.status_code == 200
    assert f'{API_PREFIX}/dashboard?api_key={digest}'.encode() in rv.data


def test_timetable_data_endpoint(monkeypatch):
    import json
    from hompi import api as api_mod

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    client = app.test_client()

    # Default (active timetable)
    rv = client.get(f'{API_PREFIX}/_timetable_data')
    assert rv.status_code == 200
    assert rv.content_type == 'application/json'
    data = json.loads(rv.data)
    assert 'timetables' in data
    assert 'active_timetable_id' in data
    assert 'selected_timetable_id' in data
    assert 'days' in data
    assert 'time_slots' in data
    assert len(data['timetables']) > 0
    assert len(data['days']) >= 7

    # Specific timetable ID
    rv2 = client.get(f'{API_PREFIX}/_timetable_data/2')
    assert rv2.status_code == 200
    data2 = json.loads(rv2.data)
    assert data2['selected_timetable_id'] == 2
    assert data2['selected_timetable']['description'] == 'Automatic'
    assert len(data2['time_slots']) > 0


def test_timetable_data_auth_gate(monkeypatch):
    import hashlib
    from hompi import api as api_mod

    digest = hashlib.md5(b'testkey').hexdigest().upper()
    monkeypatch.setattr(api_mod, 'API_KEY', digest)
    client = app.test_client()

    # Forbidden without key
    rv = client.get(f'{API_PREFIX}/_timetable_data')
    assert rv.status_code == 403

    # Forbidden with wrong key
    rv_bad = client.get(f'{API_PREFIX}/_timetable_data?api_key=WRONGKEY')
    assert rv_bad.status_code == 403

    # Success with correct key
    rv_ok = client.get(f'{API_PREFIX}/_timetable_data?api_key={digest}')
    assert rv_ok.status_code == 200


def test_timetable_data_not_found(monkeypatch):
    from hompi import api as api_mod

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    client = app.test_client()
    rv = client.get(f'{API_PREFIX}/_timetable_data/999999')
    assert rv.status_code == 404


def test_build_timetable_data_helper():
    from hompi.api import _build_timetable_data

    # Test loading default/active
    data_default = _build_timetable_data()
    assert data_default is not None
    assert 'timetables' in data_default
    assert 'active_timetable_id' in data_default
    assert 'days' in data_default
    assert 'time_slots' in data_default
    assert len(data_default['days']) >= 7

    # Test loading specific timetable
    data_tt2 = _build_timetable_data(2)
    assert data_tt2 is not None
    assert data_tt2['selected_timetable_id'] == 2
    assert data_tt2['selected_timetable']['description'] == 'Automatic'
    assert len(data_tt2['time_slots']) > 0

    # Test loading non-existent timetable
    data_none = _build_timetable_data(999999)
    assert data_none is None


def test_timetable_day_type_grouping(monkeypatch):
    """Test grouping days under gm_timetable_day_type for timetable visualization."""
    import json
    from hompi import api as api_mod
    from hompi.api import _build_timetable_data

    # Timetable 2: Automatic
    data_tt2 = _build_timetable_data(2)
    assert data_tt2 is not None
    assert 'day_types' in data_tt2

    day_types_tt2 = {dt['description']: dt for dt in data_tt2['day_types']}
    assert 'Weekday' in day_types_tt2
    assert day_types_tt2['Weekday']['days_using'] == [
        'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday'
    ]
    assert day_types_tt2['Weekday']['short_days_using'] == [
        'Mon', 'Tue', 'Wed', 'Thu', 'Fri'
    ]
    assert day_types_tt2['Weekday']['day_keys_using'] == [
        'monday', 'tuesday', 'wednesday', 'thursday', 'friday'
    ]

    assert 'Pre-holiday' in day_types_tt2
    assert day_types_tt2['Pre-holiday']['days_using'] == ['Saturday', 'Pre-holiday']

    assert 'Holiday' in day_types_tt2
    assert day_types_tt2['Holiday']['days_using'] == ['Sunday', 'Holiday']

    assert 'slots' not in day_types_tt2['Weekday']

    weekday_id = str(day_types_tt2['Weekday']['id'])
    preholiday_id = str(day_types_tt2['Pre-holiday']['id'])
    holiday_id = str(day_types_tt2['Holiday']['id'])

    # In time_slots, verify specific area programming in timetable 2
    slot_interval_1800 = next(
        s for s in data_tt2['time_slots'] if s['time_start'] == 1800
    )
    weekday_active = slot_interval_1800['day_types'][weekday_id]
    assert len(weekday_active['areas']) == 4
    area_names = [a['area_name'] for a in weekday_active['areas']]
    assert 'Cucina' in area_names
    assert 'Soggiorno' in area_names
    assert 'Camera' in area_names
    assert 'Cameretta' in area_names
    # Check Cucina preset is Comfort, Camera is Economy
    cucina = next(a for a in weekday_active['areas'] if a['area_name'] == 'Cucina')
    camera = next(a for a in weekday_active['areas'] if a['area_name'] == 'Camera')
    assert cucina['temp_desc'] == 'Comfort'
    assert camera['temp_desc'] == 'Economy'

    # Slot with no specific area programming has empty areas
    slot_interval_0000 = next(
        s for s in data_tt2['time_slots'] if s['time_start'] == 0
    )
    assert slot_interval_0000['day_types'][weekday_id]['areas'] == []

    # Verify each time_slot contains day_types mapping
    assert len(data_tt2['time_slots']) > 0
    first_slot = data_tt2['time_slots'][0]
    assert 'day_types' in first_slot
    assert weekday_id in first_slot['day_types']
    assert preholiday_id in first_slot['day_types']
    assert holiday_id in first_slot['day_types']

    # Timetable 1: Manual (all days assigned to Manual day_type)
    data_tt1 = _build_timetable_data(1)
    assert data_tt1 is not None
    assert len(data_tt1['day_types']) == 1
    assert data_tt1['day_types'][0]['description'] == 'Manual'
    assert len(data_tt1['day_types'][0]['days_using']) == 9
    assert 'Monday' in data_tt1['day_types'][0]['days_using']
    assert 'Pre-holiday' in data_tt1['day_types'][0]['days_using']
    assert 'Holiday' in data_tt1['day_types'][0]['days_using']

    # Test via JSON endpoint
    monkeypatch.setattr(api_mod, 'API_KEY', '')
    client = app.test_client()
    rv = client.get(f'{API_PREFIX}/_timetable_data/2')
    assert rv.status_code == 200
    res_data = json.loads(rv.data)
    assert 'day_types' in res_data
    assert len(res_data['day_types']) == 3
    dt_names = [dt['description'] for dt in res_data['day_types']]
    assert 'Weekday' in dt_names
    assert res_data['time_slots'][0]['day_types'][weekday_id] is not None


def test_area_routes_registered():
    rules = {rule.rule for rule in app.url_map.iter_rules()}
    assert '{}/_create_area'.format(API_PREFIX) in rules
    assert '{}/_update_area/<int:area_id>'.format(API_PREFIX) in rules
    assert '{}/_delete_area/<int:area_id>'.format(API_PREFIX) in rules


def test_area_endpoints_auth_gate(monkeypatch):
    import hashlib
    from hompi import api as api_mod

    digest = hashlib.md5(b'area-secret').hexdigest().upper()
    monkeypatch.setattr(api_mod, 'API_KEY', digest)
    client = app.test_client()

    assert client.post(f'{API_PREFIX}/_create_area', json={}).status_code == 403
    assert client.put(f'{API_PREFIX}/_update_area/1', json={}).status_code == 403
    assert client.delete(f'{API_PREFIX}/_delete_area/1').status_code == 403


def test_create_update_delete_area_lifecycle(monkeypatch):
    import json
    from hompi import api as api_mod, db

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    signaled = []
    monkeypatch.setattr(api_mod, '_signal_server', lambda: signaled.append(True))
    client = app.test_client()

    # Create with required fields only
    rv_create = client.post(
        f'{API_PREFIX}/_create_area',
        json={
            'area_name': 'Studio',
            'mqtt_temp_name': 'studio_temp',
            'mqtt_cur_temp_c_regex': r'{"temperature":\s*([\d.]+)}',
        },
    )
    assert rv_create.status_code == 201
    created = json.loads(rv_create.data)
    area_id = created['id']
    assert created['area_name'] == 'Studio'
    assert created['mqtt_temp_name'] == 'studio_temp'
    assert created['temp_calibration'] == 0
    assert created['enabled'] == 1
    assert created['mqtt_trv_name'] is None
    assert len(signaled) == 1

    # Partial update
    rv_update = client.put(
        f'{API_PREFIX}/_update_area/{area_id}',
        json={
            'area_name': 'Studio 2',
            'temp_calibration': -2,
            'mqtt_trv_name': 'studio_trv',
            'enabled': False,
        },
    )
    assert rv_update.status_code == 200
    updated = json.loads(rv_update.data)
    assert updated['id'] == area_id
    assert updated['area_name'] == 'Studio 2'
    assert updated['mqtt_temp_name'] == 'studio_temp'
    assert updated['temp_calibration'] == -2
    assert updated['mqtt_trv_name'] == 'studio_trv'
    assert updated['enabled'] == 0
    assert len(signaled) == 2

    # Attach FK references in gm_timetable_type_data_area and gm_control
    dbmgr = db.DatabaseManager()
    orig_main = dbmgr.query("SELECT main_area_id FROM gm_control LIMIT 1").fetchone()[0]
    ttd_id = dbmgr.query("SELECT id FROM gm_timetable_type_data LIMIT 1").fetchone()[0]
    temp_id = dbmgr.query("SELECT id FROM gm_temp LIMIT 1").fetchone()[0]
    dbmgr.query(
        "INSERT INTO gm_timetable_type_data_area (timetable_type_data_id, area_id, temp_id) VALUES (?, ?, ?)",
        (ttd_id, area_id, temp_id),
    )
    dbmgr.query("UPDATE gm_control SET main_area_id = ?", (area_id,))

    try:
        rv_delete = client.delete(f'{API_PREFIX}/_delete_area/{area_id}')
        assert rv_delete.status_code == 200
        assert json.loads(rv_delete.data) == {'deleted': area_id}
        assert len(signaled) == 3

        assert api_mod._fetch_area(dbmgr, area_id) is None
        fk_rows = dbmgr.query(
            "SELECT id FROM gm_timetable_type_data_area WHERE area_id = ?",
            (area_id,),
        ).fetchall()
        assert fk_rows == []
        new_main = dbmgr.query("SELECT main_area_id FROM gm_control LIMIT 1").fetchone()[0]
        assert new_main is None
    finally:
        dbmgr.query("UPDATE gm_control SET main_area_id = ?", (orig_main,))


def test_area_validation_and_not_found(monkeypatch):
    from hompi import api as api_mod

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    client = app.test_client()

    # Missing required fields
    assert client.post(f'{API_PREFIX}/_create_area', json={'area_name': 'X'}).status_code == 400
    # Empty required string
    rv_empty = client.post(
        f'{API_PREFIX}/_create_area',
        json={
            'area_name': '  ',
            'mqtt_temp_name': 't',
            'mqtt_cur_temp_c_regex': 'r',
        },
    )
    assert rv_empty.status_code == 400
    # Invalid temp_calibration (bool or string)
    rv_cal = client.post(
        f'{API_PREFIX}/_create_area',
        json={
            'area_name': 'X',
            'mqtt_temp_name': 't',
            'mqtt_cur_temp_c_regex': 'r',
            'temp_calibration': True,
        },
    )
    assert rv_cal.status_code == 400

    # Non-existent area on update/delete
    assert client.put(f'{API_PREFIX}/_update_area/999999', json={'area_name': 'Y'}).status_code == 404
    assert client.delete(f'{API_PREFIX}/_delete_area/999999').status_code == 404

    # Empty update payload
    assert client.put(f'{API_PREFIX}/_update_area/1', json={}).status_code == 400


def test_dashboard_page_has_areas_link(monkeypatch):
    from hompi import api as api_mod
    from hompi.config import config

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    monkeypatch.setattr(config, 'DASHBOARD_API_URL', None)
    client = app.test_client()
    rv = client.get(f'{API_PREFIX}/dashboard')
    assert rv.status_code == 200
    assert f'{API_PREFIX}/areas'.encode() in rv.data
    assert b'Areas' in rv.data


def test_areas_page_renders_and_preserves_api_key(monkeypatch):
    import hashlib
    from hompi import api as api_mod
    from hompi.config import config

    secret = 'areas-ui-secret'
    digest = hashlib.md5(secret.encode('utf-8')).hexdigest().upper()
    monkeypatch.setattr(api_mod, 'API_KEY', digest)
    monkeypatch.setattr(config, 'DASHBOARD_API_URL', None)

    client = app.test_client()
    rv = client.get(f'{API_PREFIX}/areas?api_key={digest}')
    assert rv.status_code == 200
    assert b'text/html' in rv.content_type.encode()
    assert b'Areas' in rv.data
    assert f'{API_PREFIX}/dashboard?api_key={digest}'.encode() in rv.data
    assert f'{API_PREFIX}/_get_list/area'.encode() in rv.data
    assert f'{API_PREFIX}/_create_area'.encode() in rv.data
    assert f'{API_PREFIX}/_update_area'.encode() in rv.data
    assert f'{API_PREFIX}/_delete_area'.encode() in rv.data


def test_areas_page_uses_remote_dashboard_api_url_directly(monkeypatch):
    from hompi import api as api_mod
    from hompi.config import config

    monkeypatch.setattr(api_mod, 'API_KEY', 'ABCD1234')
    monkeypatch.setattr(
        config, 'DASHBOARD_API_URL', 'http://192.168.1.10:5000/hompi/'
    )

    client = app.test_client()
    rv = client.get(f'{API_PREFIX}/areas?api_key=ABCD1234')
    assert rv.status_code == 200
    assert b'http://192.168.1.10:5000/hompi/_get_list/area' in rv.data
    assert b'http://192.168.1.10:5000/hompi/_create_area' in rv.data
    assert b'http://192.168.1.10:5000/hompi/_update_area' in rv.data
    assert b'http://192.168.1.10:5000/hompi/_delete_area' in rv.data


def test_get_list_area_returns_gm_area_rows(monkeypatch):
    import json
    from hompi import api as api_mod

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    client = app.test_client()

    rv = client.get(f'{API_PREFIX}/_get_list/area')
    assert rv.status_code == 200
    rows = json.loads(rv.data)
    assert isinstance(rows, list)
    assert len(rows) > 0
    assert 'area_name' in rows[0]
    assert 'mqtt_temp_name' in rows[0]
    assert 'enabled' in rows[0]

    first_id = rows[0]['id']
    rv_one = client.get(f'{API_PREFIX}/_get_list/area/{first_id}')
    assert rv_one.status_code == 200
    one_rows = json.loads(rv_one.data)
    assert len(one_rows) == 1
    assert one_rows[0]['id'] == first_id


def test_area_endpoints_cors_headers(monkeypatch):
    from hompi import api as api_mod

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    client = app.test_client()

    for path in (
        f'{API_PREFIX}/_get_list/area',
        f'{API_PREFIX}/_create_area',
        f'{API_PREFIX}/_update_area/1',
        f'{API_PREFIX}/_delete_area/1',
    ):
        rv_opt = client.options(path)
        assert rv_opt.status_code == 200
        assert rv_opt.headers.get('Access-Control-Allow-Origin') == '*'
        assert 'DELETE' in rv_opt.headers.get('Access-Control-Allow-Methods', '')
        assert 'Content-Type' in rv_opt.headers.get('Access-Control-Allow-Headers', '')


def test_area_enabled_three_states_and_escape_handler(monkeypatch):
    import json
    from hompi import api as api_mod
    from hompi.config import config

    monkeypatch.setattr(api_mod, 'API_KEY', '')
    monkeypatch.setattr(config, 'DASHBOARD_API_URL', None)
    monkeypatch.setattr(api_mod, '_signal_server', lambda: None)
    client = app.test_client()

    # UI renders 3 enabled modes and Escape handler
    rv_page = client.get(f'{API_PREFIX}/areas')
    assert rv_page.status_code == 200
    assert b'0 \xe2\x80\x94 Disabled' in rv_page.data
    assert b'1 \xe2\x80\x94 Read-only area' in rv_page.data
    assert b'2 \xe2\x80\x94 Controlled area' in rv_page.data
    assert b"event.key === 'Escape'" in rv_page.data

    # API accepts enabled=2 (controlled area) and rejects enabled=3
    rv_create = client.post(
        f'{API_PREFIX}/_create_area',
        json={
            'area_name': 'CtrlArea',
            'mqtt_temp_name': 'ctrl_temp',
            'mqtt_cur_temp_c_regex': 'r',
            'enabled': 2,
        },
    )
    assert rv_create.status_code == 201
    created = json.loads(rv_create.data)
    assert created['enabled'] == 2
    area_id = created['id']

    try:
        rv_bad = client.put(
            f'{API_PREFIX}/_update_area/{area_id}',
            json={'enabled': 3},
        )
        assert rv_bad.status_code == 400

        rv_ro = client.put(
            f'{API_PREFIX}/_update_area/{area_id}',
            json={'enabled': 1},
        )
        assert rv_ro.status_code == 200
        assert json.loads(rv_ro.data)['enabled'] == 1
    finally:
        client.delete(f'{API_PREFIX}/_delete_area/{area_id}')


