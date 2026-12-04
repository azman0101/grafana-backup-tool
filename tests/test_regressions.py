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
                           side_effect=lambda did, v, *a, **k: seen.append((did, v)) or (200, {'version': v})):
        save_dashboard_versions.get_versions_and_save(
            [{'uid': 'abc', 'id': 7, 'title': 'T'}], str(tmp_path), 'log.txt', 'http://g', {}, True, None, False, False, True)
    assert seen == [(7, 1), (7, 2)]


# --- delete / library elements / archive --------------------------------------

def _fake_grafana_dashboards(boards, deletable):
    """Paged search over a mutable list; delete removes only deletable uids."""
    remaining = list(boards)
    searched = []

    def search(page, limit, *a):
        searched.append(page)
        return remaining[(page - 1) * limit: page * limit]

    def delete(uid, *a):
        if uid not in deletable:
            return 403
        remaining[:] = [b for b in remaining if b['uid'] != uid]
        return 200
    return remaining, searched, search, delete


def _run_delete(boards, deletable, limit):
    from grafana_backup import delete_dashboards
    remaining, searched, search, delete = _fake_grafana_dashboards(boards, deletable)
    real = delete_dashboards.collect_all_dashboards
    with mock.patch.object(delete_dashboards, 'get_all_dashboards_in_grafana', side_effect=search), \
         mock.patch.object(delete_dashboards, 'delete_dashboard_by_uid', side_effect=delete) as d, \
         mock.patch.object(delete_dashboards, 'collect_all_dashboards',
                           side_effect=lambda *a, **k: real(*a[:5], limit=limit)):
        delete_dashboards.delete_dashboards_above_Ver6_2('http://g', {}, True, None, False, False, True)
    return remaining, searched, d


def test_delete_dashboards_collects_every_page_before_deleting():
    boards = [{'uid': 'u{0}'.format(i), 'title': str(i)} for i in range(7)]
    remaining, searched, d = _run_delete(boards, {b['uid'] for b in boards}, limit=3)
    assert remaining == [] and d.call_count == 7
    assert searched == [1, 2, 3, 4]          # listing done before any delete


def test_delete_dashboards_mixed_permissions_reaches_later_pages():
    # a full first page of non-deletable dashboards must not hide page 2
    locked = [{'uid': 'locked{0}'.format(i), 'title': 'l'} for i in range(3)]
    boards = locked + [{'uid': 'ok', 'title': 'ok'}]
    remaining, searched, d = _run_delete(boards, {'ok'}, limit=3)
    assert [b['uid'] for b in remaining] == [b['uid'] for b in locked]
    assert d.call_count == 4


def test_collect_all_dashboards_stops_when_server_ignores_paging():
    from grafana_backup import delete_dashboards
    same = [{'uid': 'a', 'title': 'a'}]
    with mock.patch.object(delete_dashboards, 'get_all_dashboards_in_grafana', return_value=same) as s:
        assert delete_dashboards.collect_all_dashboards('http://g', {}, True, None, False) == same
    assert s.call_count == 2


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


def _make_run(tmp_path, ts, components=('dashboards', 'folders')):
    for c in components:
        d = tmp_path / c / ts
        d.mkdir(parents=True)
        (d / 'x.json').write_text('{}')


def _archive(tmp_path, ts):
    from grafana_backup import archive
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        archive.main({}, {'BACKUP_DIR': '.', 'TIMESTAMP': ts})
    finally:
        os.chdir(cwd)


def test_archive_failure_keeps_sources_and_previous_archive(tmp_path):
    _make_run(tmp_path, 'ts')
    previous = tmp_path / 'ts.tar.gz'
    previous.write_bytes(b'previous archive')
    real_add = tarfile.TarFile.add
    calls = []

    def flaky_add(self, name, *a, **k):
        calls.append(name)
        if len(calls) == 2:
            raise OSError('disk full')
        return real_add(self, name, *a, **k)
    with mock.patch.object(tarfile.TarFile, 'add', flaky_add), pytest.raises(OSError):
        _archive(tmp_path, 'ts')
    assert previous.read_bytes() == b'previous archive'
    assert (tmp_path / 'folders' / 'ts' / 'x.json').exists()
    assert (tmp_path / 'dashboards' / 'ts' / 'x.json').exists()
    assert not list(tmp_path.glob('*.part'))


def test_archive_success_is_complete_and_readable(tmp_path):
    _make_run(tmp_path, 'ts')
    _archive(tmp_path, 'ts')
    with tarfile.open(tmp_path / 'ts.tar.gz') as t:
        names = t.getnames()
    assert './folders/ts/x.json' in names and './dashboards/ts/x.json' in names
    assert not (tmp_path / 'folders').exists() and not list(tmp_path.glob('*.part'))
    assert oct((tmp_path / 'ts.tar.gz').stat().st_mode & 0o777) == oct(0o666 & ~_current_umask())


def _current_umask():
    u = os.umask(0)
    os.umask(u)
    return u


@pytest.mark.parametrize('components,expected', [
    (None, ['dashboard']),                                  # plain restore: policy tree untouched
    ('notification-policy', ['notification_policys']),      # explicit opt-in
    ('dashboards,notification-policy', ['dashboard', 'notification_policys']),
])
def test_notification_policies_restored_only_when_explicit(tmp_path, components, expected):
    (tmp_path / 'a.dashboard').write_text('{}')
    (tmp_path / 'p.notification_policys').write_text('{}')
    called = []
    funcs = {'dashboard': lambda a, s, p: called.append('dashboard'),
             'notification_policys': lambda a, s, p: called.append('notification_policys')}
    restore.restore_components({'--components': components}, {}, funcs, str(tmp_path))
    assert called == expected


# --- Grafana 12/13 regressions found by tests/integration ---------------------

def test_dashboard_versions_use_uid_endpoint_with_pagination():
    pages = {
        'http://g/api/dashboards/uid/abc/versions': (200, {'versions': [{'version': 3}], 'continueToken': 'n1'}),
        'http://g/api/dashboards/uid/abc/versions?continueToken=n1': (200, {'versions': [{'version': 2}], 'continueToken': ''}),
    }
    with mock.patch.object(dashboardApi, 'send_grafana_get', side_effect=lambda url, *a: pages[url]):
        status, content = dashboardApi.get_dashboard_versions(7, 'http://g', {}, True, None, False, uid='abc')
    assert status == 200 and [v['version'] for v in content['versions']] == [3, 2]


def test_dashboard_versions_fall_back_to_id_endpoint_on_old_grafana():
    calls = []

    def fake(url, *a):
        calls.append(url)
        return (404, {}) if '/uid/' in url else (200, [{'version': 1}])
    with mock.patch.object(dashboardApi, 'send_grafana_get', side_effect=fake):
        assert dashboardApi.get_dashboard_versions(7, 'http://g', {}, True, None, False, uid='abc') == (200, [{'version': 1}])
        assert dashboardApi.get_version(7, 1, 'http://g', {}, True, None, False, uid='abc')[0] == 200
    assert calls[1] == 'http://g/api/dashboards/id/7/versions'
    assert calls[3] == 'http://g/api/dashboards/id/7/versions/1'


def test_dashboard_restore_sends_folder_uid(tmp_path):
    from grafana_backup import create_dashboard
    p = tmp_path / 'd.dashboard'
    p.write_text(json.dumps({'dashboard': {'uid': 'd', 'title': 'D', 'id': 5},
                             'meta': {'folderUid': 'ops', 'folderUrl': '/dashboards/f/ops/ops'}}))
    sent = {}
    with mock.patch.object(create_dashboard, 'get_folder_id', return_value=42), \
         mock.patch.object(create_dashboard, 'create_dashboard',
                           side_effect=lambda payload, *a: sent.update(json.loads(payload)) or (200, {})):
        create_dashboard.main({}, base_settings(HTTP_POST_HEADERS={}), str(p))
    assert sent['folderUid'] == 'ops' and sent['folderId'] == 42 and sent['dashboard']['id'] is None


# --- review #15: truncated version history must never be exported as complete ---

def _versions_responses(responses):
    calls = []

    def fake(url, *a):
        calls.append(url)
        return responses[len(calls) - 1]
    return calls, fake


def test_dashboard_versions_second_page_error_raises():
    calls, fake = _versions_responses([
        (200, {'versions': [{'version': 3}], 'continueToken': 'n1'}),
        (503, 'Service Unavailable'),
    ])
    with mock.patch.object(dashboardApi, 'send_grafana_get', side_effect=fake), \
         pytest.raises(dashboardApi.DashboardVersionsError, match='page 2.*503'):
        dashboardApi.get_dashboard_versions(7, 'http://g', {}, True, None, False, uid='abc')
    assert len(calls) == 2 and not any('/id/' in c for c in calls)   # no fallback


@pytest.mark.parametrize('second_page', [
    (200, '<html>proxy</html>'),               # not JSON
    (200, {'versions': 'oops'}),               # wrong shape
])
def test_dashboard_versions_malformed_later_page_raises(second_page):
    _, fake = _versions_responses([(200, {'versions': [{'version': 3}], 'continueToken': 'n1'}), second_page])
    with mock.patch.object(dashboardApi, 'send_grafana_get', side_effect=fake), \
         pytest.raises(dashboardApi.DashboardVersionsError, match='page 2'):
        dashboardApi.get_dashboard_versions(7, 'http://g', {}, True, None, False, uid='abc')


@pytest.mark.parametrize('first_page', [(500, {'message': 'boom'}), (403, {'message': 'denied'}),
                                        (200, '<html>proxy</html>'), (200, [1, 2])])
def test_dashboard_versions_first_page_failure_raises_without_fallback(first_page):
    calls, fake = _versions_responses([first_page])
    with mock.patch.object(dashboardApi, 'send_grafana_get', side_effect=fake), \
         pytest.raises(dashboardApi.DashboardVersionsError, match='page 1'):
        dashboardApi.get_dashboard_versions(7, 'http://g', {}, True, None, False, uid='abc')
    assert calls == ['http://g/api/dashboards/uid/abc/versions']


def test_save_dashboard_versions_fails_on_truncated_history(tmp_path):
    def broken(*a, **k):
        raise dashboardApi.DashboardVersionsError('listing versions of dashboard abc failed on page 2')
    with mock.patch.object(save_dashboard_versions, 'get_dashboard_versions', side_effect=broken), \
         mock.patch.object(save_dashboard_versions, 'get_version') as gv, \
         pytest.raises(dashboardApi.DashboardVersionsError):
        save_dashboard_versions.get_versions_and_save(
            [{'uid': 'abc', 'id': 7, 'title': 'T'}], str(tmp_path), 'log.txt', 'http://g', {}, True, None, False, False, True)
    assert not gv.called and not list(tmp_path.rglob('*.version'))


def test_save_aborts_without_archive_on_truncated_history(monkeypatch):
    from grafana_backup import save

    def broken(args, settings):
        raise dashboardApi.DashboardVersionsError('page 2 failed')
    archive_called = mock.Mock()
    monkeypatch.setattr(save, 'api_checks', lambda s: (200, {}, True, True, True, True))
    monkeypatch.setattr(save, 'save_dashboard_versions', broken)
    monkeypatch.setattr(save, 'archive', archive_called)
    with pytest.raises(SystemExit) as exit_info:
        save.main({'--components': 'dashboard-versions', '--no-archive': False}, {})
    assert exit_info.value.code == 1 and not archive_called.called


def test_dashboard_versions_legacy_plain_list_on_uid_endpoint():
    # Grafana 10.x answers /api/dashboards/uid/{uid}/versions with a plain list (found by tests/integration)
    calls, fake = _versions_responses([(200, [{'version': 2}, {'version': 1}])])
    with mock.patch.object(dashboardApi, 'send_grafana_get', side_effect=fake):
        status, content = dashboardApi.get_dashboard_versions(7, 'http://g', {}, True, None, False, uid='abc')
    assert status == 200 and [v['version'] for v in content['versions']] == [2, 1] and len(calls) == 1
