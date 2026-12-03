"""End-to-end backup/restore round trip against a real Grafana instance.

Skipped unless GRAFANA_IT_URL is set, e.g.:

    docker run -d -p 3000:3000 -e GF_SECURITY_ADMIN_PASSWORD=admin grafana/grafana:13.3.2
    GRAFANA_IT_URL=http://localhost:3000 pytest tests/integration -v

The instance should be disposable: the test creates, deletes and restores objects.
Steps are ordered and share state through the module-scoped `ctx` fixture.
"""
import glob
import os
import subprocess
import sys
import tarfile
import time
import uuid

import pytest
import requests

URL = os.environ.get('GRAFANA_IT_URL', '').rstrip('/')
ADMIN = (os.environ.get('GRAFANA_IT_ADMIN', 'admin'), os.environ.get('GRAFANA_IT_PASSWORD', 'admin'))

pytestmark = pytest.mark.skipif(not URL, reason='GRAFANA_IT_URL not set (needs a disposable Grafana)')

FOLDER_UID = 'it-folder'
DS_UID = 'it-ds'
DASH_UID = 'it-dash'
LIB_UID = 'it-lib'
RULE_UID = 'it-rule'
CONTACT_NAME = 'it-webhook'
TEAM_NAME = 'it-team'
USER_LOGIN = 'it-alice'


# --- helpers ------------------------------------------------------------------

def api(method, path, expected=(200,), **kw):
    headers = kw.pop('headers', {})
    headers.setdefault('Content-Type', 'application/json')
    r = requests.request(method, URL + path, auth=ADMIN, headers=headers, timeout=30, **kw)
    if expected and r.status_code not in expected:
        raise AssertionError('{0} {1} -> {2}: {3}'.format(method, path, r.status_code, r.text[:500]))
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, r.text


def grafana_version():
    return tuple(int(x) for x in requests.get(URL + '/api/health', timeout=10).json()['version'].split('-')[0].split('.')[:3])


def run_tool(ctx, *args):
    env = dict(os.environ,
               GRAFANA_URL=URL,
               GRAFANA_TOKEN=ctx['token'],
               GRAFANA_ADMIN_ACCOUNT=ADMIN[0],
               GRAFANA_ADMIN_PASSWORD=ADMIN[1],
               BACKUP_DIR=ctx['backup_dir'],
               DEBUG='false',
               VERIFY_SSL='false')
    cmd = [sys.executable, '-c', 'from grafana_backup.cli import main; main()', *args, '--config=' + ctx['config']]
    proc = subprocess.run(cmd, cwd=ctx['workdir'], env=env, capture_output=True, text=True, timeout=600)
    output = proc.stdout + proc.stderr
    print(output)
    assert 'Traceback' not in output, output[-3000:]
    assert proc.returncode == 0, output[-3000:]
    return output


def datasource_plugin_type():
    _, plugins = api('GET', '/api/plugins?type=datasource')
    ids = {p['id'] for p in plugins}
    return 'grafana-testdata-datasource' if 'grafana-testdata-datasource' in ids else 'testdata'


# --- fixtures -----------------------------------------------------------------

@pytest.fixture(scope='module')
def ctx(tmp_path_factory):
    for _ in range(60):
        try:
            if requests.get(URL + '/api/health', timeout=5).status_code == 200:
                break
        except requests.RequestException:
            pass
        time.sleep(2)
    base = tmp_path_factory.mktemp('it')
    config = base / 'config.json'
    config.write_text('{}')
    # Token auth for the tool, as in production (service account, Grafana 9+)
    _, sa = api('POST', '/api/serviceaccounts', json={'name': 'it-backup-' + uuid.uuid4().hex[:6], 'role': 'Admin'},
                expected=(200, 201))
    _, tok = api('POST', '/api/serviceaccounts/{0}/tokens'.format(sa['id']), json={'name': 'it-' + uuid.uuid4().hex[:8]}, expected=(200, 201))
    return {'token': tok['key'], 'workdir': str(base), 'backup_dir': str(base / '_OUTPUT_'),
            'config': str(config), 'version': grafana_version(), 'ds_type': datasource_plugin_type()}


# --- seed / expectations -------------------------------------------------------

def seed(ctx):
    api('POST', '/api/folders', json={'uid': FOLDER_UID, 'title': 'IT Folder'}, expected=(200, 409, 412))
    api('POST', '/api/datasources', json={'uid': DS_UID, 'name': 'IT TestData', 'type': ctx['ds_type'], 'access': 'proxy'},
        expected=(200, 409))
    ds = {'type': ctx['ds_type'], 'uid': DS_UID}
    api('POST', '/api/library-elements', expected=(200, 400, 409), json={
        'uid': LIB_UID, 'folderUid': FOLDER_UID, 'name': 'IT library panel', 'kind': 1,
        'model': {'type': 'stat', 'title': 'IT library panel', 'datasource': ds}})
    for title in ('IT dashboard v1', 'IT dashboard'):   # two saves -> two versions
        api('POST', '/api/dashboards/db', json={'folderUid': FOLDER_UID, 'overwrite': True, 'dashboard': {
            'uid': DASH_UID, 'title': title, 'schemaVersion': 39,
            'panels': [{'id': 1, 'type': 'timeseries', 'title': 'p', 'datasource': ds,
                        'gridPos': {'x': 0, 'y': 0, 'w': 12, 'h': 8}},
                       {'id': 2, 'gridPos': {'x': 12, 'y': 0, 'w': 12, 'h': 8},
                        'libraryPanel': {'uid': LIB_UID, 'name': 'IT library panel'}}]}})
    api('POST', '/api/admin/users', json={'login': USER_LOGIN, 'email': USER_LOGIN + '@example.com',
                                         'name': 'Alice', 'password': 'S3cret-pass!'}, expected=(200, 412))
    status, team = api('POST', '/api/teams', json={'name': TEAM_NAME}, expected=(200, 409))
    if status == 200:
        _, user = api('GET', '/api/users/lookup?loginOrEmail=' + USER_LOGIN)
        api('POST', '/api/teams/{0}/members'.format(team['teamId']), json={'userId': user['id']})
    api('POST', '/api/annotations', json={'text': 'it-annotation', 'tags': ['it'], 'time': int(time.time() * 1000)})
    # Unified alerting (Grafana 9.4+ provisioning API)
    api('POST', '/api/v1/provisioning/contact-points', expected=(200, 202, 400, 409), json={
        'name': CONTACT_NAME, 'type': 'webhook', 'settings': {'url': 'http://example.invalid/hook'}})
    _, current = api('GET', '/api/v1/provisioning/policies')
    ctx['default_receiver'] = current['receiver']
    api('PUT', '/api/v1/provisioning/policies', expected=(200, 202), json={
        'receiver': current['receiver'], 'group_by': ['grafana_folder', 'alertname'],
        'routes': [{'receiver': CONTACT_NAME, 'object_matchers': [['team', '=', 'it']]}]})
    api('POST', '/api/v1/provisioning/alert-rules', expected=(201, 400, 409), json={
        'uid': RULE_UID, 'title': 'IT rule', 'folderUID': FOLDER_UID, 'ruleGroup': 'it-group',
        'condition': 'A', 'for': '1m', 'noDataState': 'OK', 'execErrState': 'OK', 'labels': {'team': 'it'},
        'data': [{'refId': 'A', 'datasourceUid': DS_UID, 'relativeTimeRange': {'from': 600, 'to': 0},
                  'model': {'refId': 'A', 'scenarioId': 'random_walk'}}]})


def policy_routes_to_contact():
    _, tree = api('GET', '/api/v1/provisioning/policies')
    return any(r.get('receiver') == CONTACT_NAME for r in tree.get('routes') or [])


def archive_members(ctx):
    archives = glob.glob(os.path.join(ctx['backup_dir'], '*.tar.gz'))
    assert len(archives) == 1, archives
    with tarfile.open(archives[0]) as t:
        return archives[0], [m for m in t.getnames()]


# --- the round trip ------------------------------------------------------------

def test_1_save(ctx):
    seed(ctx)
    run_tool(ctx, 'save')
    archive, names = archive_members(ctx)
    ctx['archive'] = archive

    def has(suffix, contains=''):
        return any(n.endswith(suffix) and contains in n for n in names)
    assert has('.folder', FOLDER_UID)
    assert has('.folder_permission', FOLDER_UID)
    assert has('.datasource', DS_UID)
    assert has('.dashboard', DASH_UID)
    assert has('.library_element')
    assert has('.team') and has('.team_member')
    assert has('.user') and has('.organization')
    assert has('.annotation')
    assert has('.alert_rule', RULE_UID)
    assert has('.contact_point') and has('.notification_policys')
    versions = [n for n in names if n.endswith('.version') and DASH_UID in n]
    assert len(versions) >= 2, 'dashboard versions not saved: {0}'.format(versions)
    # sources removed only after the archive is published, nothing partial left
    assert not glob.glob(os.path.join(ctx['backup_dir'], '*.part'))
    assert not os.path.exists(os.path.join(ctx['backup_dir'], 'dashboards'))


def test_2_wipe(ctx):
    # Unified alerting objects are not covered by `delete`: remove them through the API first
    api('DELETE', '/api/v1/provisioning/alert-rules/' + RULE_UID, expected=(204, 404))
    api('DELETE', '/api/v1/provisioning/policies', expected=(200, 202))
    _, cps = api('GET', '/api/v1/provisioning/contact-points')
    for cp in cps:
        if cp['name'] == CONTACT_NAME:
            api('DELETE', '/api/v1/provisioning/contact-points/' + cp['uid'], expected=(200, 202, 204))
    # Then the tool's own delete command. Folders holding alert rules cannot be deleted
    # (Grafana answers 400), hence the alerting cleanup first.
    run_tool(ctx, 'delete', '--components=dashboards,library-elements,folders,datasources,annotations')

    assert api('GET', '/api/dashboards/uid/' + DASH_UID, expected=None)[0] == 404
    assert api('GET', '/api/folders/' + FOLDER_UID, expected=None)[0] == 404
    assert api('GET', '/api/datasources/uid/' + DS_UID, expected=None)[0] == 404
    assert api('GET', '/api/v1/provisioning/alert-rules/' + RULE_UID, expected=None)[0] == 404
    assert not policy_routes_to_contact()


def test_3_restore(ctx):
    run_tool(ctx, 'restore', ctx['archive'])

    _, folder = api('GET', '/api/folders/' + FOLDER_UID)
    assert folder['title'] == 'IT Folder'
    _, ds = api('GET', '/api/datasources/uid/' + DS_UID)
    assert ds['name'] == 'IT TestData'
    _, dash = api('GET', '/api/dashboards/uid/' + DASH_UID)
    assert dash['dashboard']['title'] == 'IT dashboard'
    assert dash['meta'].get('folderUid') == FOLDER_UID
    _, lib = api('GET', '/api/library-elements/' + LIB_UID)
    assert lib['result']['folderUid'] == FOLDER_UID
    _, rule = api('GET', '/api/v1/provisioning/alert-rules/' + RULE_UID)
    assert rule['folderUID'] == FOLDER_UID and rule['title'] == 'IT rule'
    _, cps = api('GET', '/api/v1/provisioning/contact-points')
    assert CONTACT_NAME in {cp['name'] for cp in cps}
    _, teams = api('GET', '/api/teams/search?name=' + TEAM_NAME)
    assert teams['totalCount'] == 1
    _, anns = api('GET', '/api/annotations?tags=it')
    assert any(a['text'] == 'it-annotation' for a in anns)
    # A plain restore must NOT replace the notification policy tree
    assert not policy_routes_to_contact()


def test_4_restore_is_idempotent(ctx):
    # Restoring over existing objects must not crash (datasource 409 -> update, rules -> update...)
    run_tool(ctx, 'restore', ctx['archive'])
    assert api('GET', '/api/dashboards/uid/' + DASH_UID)[0] == 200


def test_5_restore_notification_policy_explicitly(ctx):
    run_tool(ctx, 'restore', '--components=notification-policy', ctx['archive'])
    assert policy_routes_to_contact()
    _, tree = api('GET', '/api/v1/provisioning/policies')
    # Restored with X-Disable-Provenance: still editable from the UI
    assert tree.get('provenance') in (None, '')
