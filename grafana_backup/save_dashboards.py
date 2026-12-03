import os
from concurrent.futures import ThreadPoolExecutor
from grafana_backup.dashboardApi import search_dashboard, get_dashboard
from grafana_backup.commons import print_horizontal_line, save_json


def main(args, settings):
    backup_dir = settings.get('BACKUP_DIR')
    timestamp = settings.get('TIMESTAMP')
    limit = settings.get('SEARCH_API_LIMIT')
    grafana_url = settings.get('GRAFANA_URL')
    http_get_headers = settings.get('HTTP_GET_HEADERS')
    verify_ssl = settings.get('VERIFY_SSL')
    client_cert = settings.get('CLIENT_CERT')
    debug = settings.get('DEBUG')
    pretty_print = settings.get('PRETTY_PRINT')
    uid_support = settings.get('DASHBOARD_UID_SUPPORT')
    uid_dashboard_slug_suffix = settings.get('UID_DASHBOARD_SLUG_SUFFIX')
    paging_support = settings.get('PAGING_SUPPORT')
    workers = settings.get('DASHBOARD_FETCH_WORKERS') or 1

    folder_path = '{0}/dashboards/{1}'.format(backup_dir, timestamp)
    log_file = 'dashboards_{0}.txt'.format(timestamp)

    if not os.path.exists(folder_path):
        os.makedirs(folder_path)
    # The log file is appended to page by page: start from an empty file
    open(os.path.join(folder_path, log_file), 'w').close()

    if paging_support:
        save_dashboards_above_Ver6_2(folder_path, log_file, grafana_url, http_get_headers, verify_ssl, client_cert, debug, pretty_print, uid_support, uid_dashboard_slug_suffix, workers)
    else:
        save_dashboards(folder_path, log_file, limit, grafana_url, http_get_headers, verify_ssl, client_cert, debug, pretty_print, uid_support, uid_dashboard_slug_suffix, workers)


def get_all_dashboards_in_grafana(page, limit, grafana_url, http_get_headers, verify_ssl, client_cert, debug):
    (status, content) = search_dashboard(page,
                                         limit,
                                         grafana_url,
                                         http_get_headers,
                                         verify_ssl, client_cert,
                                         debug)
    if status == 200:
        dashboards = content
        print("There are {0} dashboards:".format(len(dashboards)))

        # Optimized: Batch prints to improve performance
        chunk_size = 1000
        for i in range(0, len(dashboards), chunk_size):
            chunk = dashboards[i:i + chunk_size]
            print('\n'.join('name: {0}'.format(board['title']) for board in chunk))

        return dashboards
    else:
        print("get dashboards failed, status: {0}, msg: {1}".format(status, content))
        return []


def save_dashboard_setting(dashboard_name, file_name, dashboard_settings, folder_path, pretty_print):
    file_path = save_json(file_name, dashboard_settings, folder_path, 'dashboard', pretty_print)
    print("dashboard: {0} -> saved to: {1}".format(dashboard_name, file_path))


def get_individual_dashboard_setting_and_save(dashboards, folder_path, log_file, grafana_url, http_get_headers, verify_ssl, client_cert, debug, pretty_print, uid_support, slug_suffix, workers=1):
    file_path = folder_path + '/' + log_file
    if not dashboards:
        return

    def board_uri_of(board):
        return "uid/{0}".format(board['uid']) if uid_support else board['uri']

    def fetch(board):
        return get_dashboard(board_uri_of(board), grafana_url, http_get_headers, verify_ssl, client_cert, debug)

    workers = max(1, int(workers))
    if workers > 1:
        # Fetch concurrently, but keep results (and therefore the log file) in search order
        with ThreadPoolExecutor(max_workers=min(workers, len(dashboards))) as executor:
            results = executor.map(fetch, dashboards)
            pairs = list(zip(dashboards, results))
    else:
        pairs = ((board, fetch(board)) for board in dashboards)

    with open(u"{0}".format(file_path), 'a') as f:
        for board, (status, content) in pairs:
            board_uri = board_uri_of(board)
            if status == 200:
                file_name = build_filename(board_uri, content, uid_support, slug_suffix)
                save_dashboard_setting(
                    board['title'],
                    file_name,
                    content,
                    folder_path,
                    pretty_print
                )
                f.write('{0}\t{1}\n'.format(board_uri, board['title']))
            else:
                print("get dashboard {0} failed, status: {1}, msg: {2}".format(board_uri, status, content))


def build_filename(board_uri, content, uid_support, slug_suffix):
    file_name = board_uri
    if not uid_support:
        return file_name
    if not slug_suffix:
        return file_name
    slug = content.get("meta", {}).get("slug")
    suffix = "" if slug is None else "-" + slug
    file_name = "{0}{1}".format(board_uri, suffix)
    return file_name


def save_dashboards_above_Ver6_2(folder_path, log_file, grafana_url, http_get_headers, verify_ssl, client_cert, debug, pretty_print, uid_support, slug_suffix, workers=1):
    limit = 5000  # limit is 5000 above V6.2+
    current_page = 1
    while True:
        dashboards = get_all_dashboards_in_grafana(current_page, limit, grafana_url, http_get_headers, verify_ssl, client_cert, debug)
        print_horizontal_line()
        if len(dashboards) == 0:
            break
        else:
            current_page += 1
        get_individual_dashboard_setting_and_save(dashboards, folder_path, log_file, grafana_url, http_get_headers, verify_ssl, client_cert, debug, pretty_print, uid_support, slug_suffix, workers)
        print_horizontal_line()


def save_dashboards(folder_path, log_file, limit, grafana_url, http_get_headers, verify_ssl, client_cert, debug, pretty_print, uid_support, slug_suffix, workers=1):
    current_page = 1
    dashboards = get_all_dashboards_in_grafana(current_page, limit, grafana_url, http_get_headers, verify_ssl, client_cert, debug)
    print_horizontal_line()
    get_individual_dashboard_setting_and_save(dashboards, folder_path, log_file, grafana_url, http_get_headers, verify_ssl, client_cert, debug, pretty_print, uid_support, slug_suffix, workers)
    print_horizontal_line()
