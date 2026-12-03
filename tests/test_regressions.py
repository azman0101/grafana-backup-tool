"""Regression tests for fixes cherry-picked from upstream PRs and the fork audit.

They run without a Grafana instance: HTTP calls are monkeypatched.
"""
import io
import json
import os
import tarfile
from unittest import mock

import pytest
from packaging import version

from grafana_backup import api_checks, dashboardApi, grafanaSettings, restore, save_dashboards
from grafana_backup import save_dashboard_versions


class FakeResponse:
    def __init__(self, status_code=200, body=None, text=None):
        self.status_code = status_code
        self._body = body
        self.text = text if text is not None else (json.dumps(body) if body is not None else '')

    def json(self):
        if self._body is None:
            raise ValueError('no json')
        return self._body


# --- settings ---------------------------------------------------------------

def load_settings(monkeypatch, tmp_path, **env):
    cfg = tmp_path / 'cfg.json'
    cfg.write_text(json.dumps({'grafana': {'url': 'http://grafana:3000/'}}))
    for k in ('GRAFANA_URL', 'GRAFANA_HEADERS', 'GRAFANA_VERSION', 'DASHBOARD_FETCH_WORKERS'):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return grafanaSettings.main(str(cfg))


def test_grafana_url_trailing_slash_is_stripped(monkeypatch, tmp_path):
    assert load_settings(monkeypatch, tmp_path)['GRAFANA_URL'] == 'http://grafana:3000'
    assert load_settings(monkeypatch, tmp_path, GRAFANA_URL='https://g.example/')['GRAFANA_URL'] == 'https://g.example'


def test_grafana_headers_values_may_contain_colons(monkeypatch, tmp_path):
    s = load_settings(monkeypatch, tmp_path, GRAFANA_HEADERS='X-Org: 1,X-Forwarded-Host:http://a:8080,')
    assert s['EXTRA_HEADERS'] == {'X-Org': '1', 'X-Forwarded-Host': 'http://a:8080'}
    assert s['HTTP_GET_HEADERS']['X-Forwarded-Host'] == 'http://a:8080'


def test_dashboard_fetch_workers_setting(monkeypatch, tmp_path):
    assert load_settings(monkeypatch, tmp_path)['DASHBOARD_FETCH_WORKERS'] == 1
    assert load_settings(monkeypatch, tmp_path, DASHBOARD_FETCH_WORKERS='8')['DASHBOARD_FETCH_WORKERS'] == 8


# --- dashboardApi -------------------------------------------------------------

def test_send_grafana_get_tolerates_non_json(monkeypatch):
    monkeypatch.setattr(dashboardApi.requests, 'get', lambda *a, **k: FakeResponse(502, text='<html>Bad gateway</html>'))
    assert dashboardApi.send_grafana_get('http://x', {}, True, None, False) == (502, '<html>Bad gateway</html>')


def test_auth_check_uses_endpoint_available_on_grafana_12(monkeypatch):
    called = {}
    monkeypatch.setattr(dashboardApi, 'send_grafana_get', lambda url, *a: called.setdefault('url', url) and (200, {}))
    dashboardApi.auth_check('http://g', {}, True, None, False)
    assert called['url'] == 'http://g/api/org'


def test_resolve_grafana_version_prefers_setting(monkeypatch):
    def boom(*a, **k):
        raise AssertionError('must not call /api/health when GRAFANA_VERSION is set')
    monkeypatch.setattr(dashboardApi.requests, 'get', boom)
    assert dashboardApi.resolve_grafana_version({'GRAFANA_VERSION': '10.4.1'}) == version.parse('10.4.1')


def test_resolve_grafana_version_detects_and_caches(monkeypatch):
    calls = []

    def fake_get(*a, **k):
        calls.append(a)
        return FakeResponse(200, {'version': '11.2.0-cloud.3'})
    monkeypatch.setattr(dashboardApi.requests, 'get', fake_get)
    settings = {'GRAFANA_URL': 'http://g'}
    assert dashboardApi.resolve_grafana_version(settings) == version.parse('11.2.0')
    assert dashboardApi.resolve_grafana_version(settings) == version.parse('11.2.0')
    assert len(calls) == 1


def test_resolve_grafana_version_clear_error_when_hidden(monkeypatch):
    monkeypatch.setattr(dashboardApi.requests, 'get', lambda *a, **k: FakeResponse(200, {'database': 'ok'}))
    with pytest.raises(Exception, match='GRAFANA_VERSION'):
        dashboardApi.resolve_grafana_version({'GRAFANA_URL': 'http://g'})


# --- api_checks -------------------------------------------------------------

def base_settings(**kw):
    s = {'GRAFANA_URL': 'http://g', 'HTTP_GET_HEADERS': {}, 'VERIFY_SSL': True, 'CLIENT_CERT': None,
         'DEBUG': False, 'API_HEALTH_CHECK': True, 'API_AUTH_CHECK': True}
    s.update(kw)
    return s


def test_api_checks_failure_returns_six_values():
    with mock.patch.object(api_checks, 'health_check', return_value=(503, 'down')):
        result = api_checks.main(base_settings())
    assert len(result) == 6 and result[0] == 503


def test_api_checks_with_all_connectivity_checks_disabled():
    with mock.patch.object(api_checks, 'uid_feature_check', return_value=(True, True)), \
         mock.patch.object(api_checks, 'paging_feature_check', return_value=True), \
         mock.patch.object(api_checks, 'contact_point_check', return_value=True):
        result = api_checks.main(base_settings(API_HEALTH_CHECK=False, API_AUTH_CHECK=False))
    assert result[0] == 200 and len(result) == 6


# --- restore ----------------------------------------------------------------

def test_component_to_extension():
    funcs = {'dashboard': 1, 'notification_policys': 2, 'library_element': 3, 'alert_rule': 4}
    assert restore.component_to_extension('dashboards', funcs) == 'dashboard'
    assert restore.component_to_extension('library-elements', funcs) == 'library_element'
    assert restore.component_to_extension('notification-policy', funcs) == 'notification_policys'
    assert restore.component_to_extension('dashboard-versions', funcs) is None


def _tar_with(name, data=b'x'):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as t:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    buf.seek(0)
    return tarfile.open(fileobj=buf, mode='r:gz')


def test_safe_extract_rejects_path_traversal(tmp_path):
    dest = tmp_path / 'out'
    dest.mkdir()
    with pytest.raises(Exception):
        restore.safe_extract(_tar_with('../evil.txt'), str(dest))
    assert not (tmp_path / 'evil.txt').exists()


def test_safe_extract_extracts_normal_members(tmp_path):
    restore.safe_extract(_tar_with('dashboards/x/a.dashboard', b'{}'), str(tmp_path))
    assert (tmp_path / 'dashboards/x/a.dashboard').read_bytes() == b'{}'


# --- save -------------------------------------------------------------------

@pytest.mark.parametrize('workers', [1, 4])
def test_dashboards_saved_in_order_and_log_kept_across_pages(tmp_path, workers):
    boards = [{'uid': 'u{0}'.format(i), 'title': 't{0}'.format(i)} for i in range(6)]
    with mock.patch.object(save_dashboards, 'get_dashboard',
                           side_effect=lambda uri, *a: (200, {'dashboard': {'uid': uri}, 'meta': {}})):
        log = 'dashboards.txt'
        open(os.path.join(tmp_path, log), 'w').close()
        for page in (boards[:3], boards[3:]):
            save_dashboards.get_individual_dashboard_setting_and_save(
                page, str(tmp_path), log, 'http://g', {}, True, None, False, False, True, False, workers)
    lines = open(os.path.join(tmp_path, log)).read().splitlines()
    assert [ln.split('\t')[0] for ln in lines] == ['uid/u{0}'.format(i) for i in range(6)]
    assert len(list(tmp_path.glob('*.dashboard'))) == 6


@pytest.mark.parametrize('payload', [
    [{'dashboardId': 7, 'version': 1}, {'dashboardId': 7, 'version': 2}],          # Grafana < 11
    {'versions': [{'version': 1}, {'version': 2}], 'continueToken': ''},            # Grafana 11+
])
def test_dashboard_versions_both_response_shapes(tmp_path, payload):
    seen = []
    with mock.patch.object(save_dashboard_versions, 'get_dashboard_versions', return_value=(200, payload)), \
         mock.patch.object(save_dashboard_versions, 'get_version',
                           side_effect=lambda did, v, *a: seen.append((did, v)) or (200, {'version': v})):
        save_dashboard_versions.get_versions_and_save(
            [{'uid': 'abc', 'id': 7, 'title': 'T'}], str(tmp_path), 'log.txt', 'http://g', {}, True, None, False, False, True)
    assert seen == [(7, 1), (7, 2)]


# --- delete / library elements / archive --------------------------------------

def test_delete_dashboards_always_requests_first_page():
    from grafana_backup import delete_dashboards
    remaining = [{'uid': 'u{0}'.format(i), 'title': str(i)} for i in range(7)]
    pages = []

    def fake_search(page, limit, *a):
        pages.append(page)
        return remaining[:3]

    def fake_delete(uid, *a):
        remaining[:] = [b for b in remaining if b['uid'] != uid]
        return 200
    with mock.patch.object(delete_dashboards, 'get_all_dashboards_in_grafana', side_effect=fake_search), \
         mock.patch.object(delete_dashboards, 'delete_dashboard_by_uid', side_effect=fake_delete):
        delete_dashboards.delete_dashboards_above_Ver6_2('http://g', {}, True, None, False, False, True)
    assert remaining == [] and set(pages) == {1}


def test_delete_dashboards_stops_when_nothing_can_be_deleted():
    from grafana_backup import delete_dashboards
    with mock.patch.object(delete_dashboards, 'get_all_dashboards_in_grafana', return_value=[{'uid': 'a', 'title': 'a'}]), \
         mock.patch.object(delete_dashboards, 'delete_dashboard_by_uid', return_value=403) as d:
        delete_dashboards.delete_dashboards_above_Ver6_2('http://g', {}, True, None, False, False, True)
    assert d.call_count == 1


@pytest.mark.parametrize('folder_uid,folder_resp,expected', [
    ('', None, ''),                                   # General folder: no lookup
    ('f1', {'uid': 'f1', 'id': 3}, 'f1'),
    ('gone', {'message': 'folder not found'}, ''),     # missing folder -> General
])
def test_library_element_folder_resolution(tmp_path, folder_uid, folder_resp, expected):
    from grafana_backup import create_library_element
    p = tmp_path / 'x.library_element'
    p.write_text(json.dumps({'name': 'panel', 'meta': {'folderUid': folder_uid}}))
    sent = {}
    with mock.patch.object(create_library_element, 'get_folder', return_value=(200, folder_resp)) as gf, \
         mock.patch.object(create_library_element, 'create_library_element',
                           side_effect=lambda payload, *a: sent.update(json.loads(payload)) or (200, {})):
        create_library_element.main({}, base_settings(HTTP_POST_HEADERS={}), str(p))
    assert sent['folderUid'] == expected
    assert gf.called == bool(folder_uid)


def test_archive_keeps_previous_runs(tmp_path):
    from grafana_backup import archive
    old = tmp_path / 'dashboards' / 'old'
    new = tmp_path / 'dashboards' / 'new'
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    (new / 'a.dashboard').write_text('{}')
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        archive.main({}, {'BACKUP_DIR': '.', 'TIMESTAMP': 'new'})
    finally:
        os.chdir(cwd)
    assert old.exists() and not new.exists() and (tmp_path / 'new.tar.gz').exists()
