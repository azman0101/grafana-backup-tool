import json
from grafana_backup.dashboardApi import get_folder_id, create_dashboard


def main(args, settings, file_path):
    grafana_url = settings.get('GRAFANA_URL')
    http_post_headers = settings.get('HTTP_POST_HEADERS')
    verify_ssl = settings.get('VERIFY_SSL')
    client_cert = settings.get('CLIENT_CERT')
    debug = settings.get('DEBUG')

    with open(file_path, 'r') as f:
        data = f.read()

    content = json.loads(data)
    content['dashboard']['id'] = None

    payload = {
        'dashboard': content['dashboard'],
        'folderId': get_folder_id(content, grafana_url, http_post_headers, verify_ssl, client_cert, debug),
        'overwrite': True
    }
    # folderId is deprecated and ignored by recent Grafana (13+ restored everything
    # into General): send the folder uid too, it takes precedence when supported.
    folder_uid = content.get('meta', {}).get('folderUid')
    if folder_uid:
        payload['folderUid'] = folder_uid

    result = create_dashboard(json.dumps(payload), grafana_url, http_post_headers, verify_ssl, client_cert, debug)
    dashboard_title = content['dashboard'].get('title', '')
    print("create dashboard {0} response status: {1}, msg: {2} \n".format(dashboard_title, result[0], result[1]))
