import json
from grafana_backup.dashboardApi import update_notification_policy, resolve_grafana_version
from packaging import version


def main(args, settings, file_path):
    grafana_url = settings.get('GRAFANA_URL')
    http_post_headers = settings.get('HTTP_POST_HEADERS')
    http_get_headers = settings.get('HTTP_GET_HEADERS')
    verify_ssl = settings.get('VERIFY_SSL')
    client_cert = settings.get('CLIENT_CERT')
    debug = settings.get('DEBUG')
    grafana_version = resolve_grafana_version(settings)

    minimum_version = version.parse('9.4.0')

    if minimum_version <= grafana_version:
        with open(file_path, 'r') as f:
            data = f.read()

        notification_policies = json.loads(data)
        # Without X-Disable-Provenance the restored policy tree is marked as
        # provisioned and becomes read-only in the Grafana UI.
        headers = dict(http_post_headers, **{'X-Disable-Provenance': 'true'})
        result = update_notification_policy(json.dumps(
            notification_policies), grafana_url, headers, verify_ssl, client_cert, debug)
        print("update notification_policy, status: {0}, msg: {1}".format(
            result[0], result[1]))
    else:
        print("Unable to update notification policy, requires Grafana version {0} or above. Current version is {1}".format(
            minimum_version, grafana_version))
