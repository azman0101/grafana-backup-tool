from grafana_backup.create_org import main as create_org
from grafana_backup.api_checks import main as api_checks
from grafana_backup.create_folder import main as create_folder
from grafana_backup.update_folder_permissions import main as update_folder_permissions
from grafana_backup.create_datasource import main as create_datasource
from grafana_backup.create_dashboard import main as create_dashboard
from grafana_backup.create_alert_channel import main as create_alert_channel
from grafana_backup.create_alert_rule import main as create_alert_rule
from grafana_backup.create_user import main as create_user
from grafana_backup.create_snapshot import main as create_snapshot
from grafana_backup.create_annotation import main as create_annotation
from grafana_backup.create_team import main as create_team
from grafana_backup.create_team_member import main as create_team_member
from grafana_backup.create_library_element import main as create_library_element
from grafana_backup.create_contact_point import main as create_contact_point
from grafana_backup.update_notification_policy import main as update_notification_policy
from grafana_backup.s3_download import main as s3_download
from grafana_backup.azure_storage_download import main as azure_storage_download
from grafana_backup.gcs_download import main as gcs_download
from glob import glob
import sys
import tarfile
import tempfile
import os
import shutil
import fnmatch
import collections


def main(args, settings):
    def open_compressed_backup(compressed_backup):
        try:
            tar = tarfile.open(fileobj=compressed_backup, mode='r:gz')
            return tar
        except Exception as e:
            print(str(e))
            sys.exit(1)

    arg_archive_file = args.get('<archive_file>', None)
    aws_s3_bucket_name = settings.get('AWS_S3_BUCKET_NAME')
    azure_storage_container_name = settings.get('AZURE_STORAGE_CONTAINER_NAME')
    gcs_bucket_name = settings.get('GCS_BUCKET_NAME')

    (status, json_resp, dashboard_uid_support, datasource_uid_support,
     paging_support, contact_point_support) = api_checks(settings)
    settings.update({'CONTACT_POINT_SUPPORT': contact_point_support})

    # Do not continue if API is unavailable or token is not valid
    if not status == 200:
        sys.exit(1)

    # Use tar data stream if S3 bucket name is specified
    if aws_s3_bucket_name:
        print('Download archives from S3:')
        s3_data = s3_download(args, settings)
        tar = open_compressed_backup(s3_data)

    elif azure_storage_container_name:
        print('Download archives from Azure:')
        azure_storage_data = azure_storage_download(args, settings)
        tar = open_compressed_backup(azure_storage_data)

    elif gcs_bucket_name:
        print('Download archives from GCS:')
        gcs_storage_data = gcs_download(args, settings)
        tar = open_compressed_backup(gcs_storage_data)

    else:
        try:
            tarfile.is_tarfile(name=arg_archive_file)
        except IOError as e:
            print(str(e))
            sys.exit(1)
        try:
            tar = tarfile.open(name=arg_archive_file, mode='r:gz')
        except Exception as e:
            print(str(e))
            sys.exit(1)

    # TODO:
    # Shell game magic warning: restore_function keys require the 's'
    # to be removed in order to match file extension names...
    restore_functions = collections.OrderedDict()
    # Folders must be restored before Library-Elements
    restore_functions['folder'] = create_folder
    restore_functions['datasource'] = create_datasource
    # Library-Elements must be restored before dashboards
    restore_functions['library_element'] = create_library_element
    restore_functions['dashboard'] = create_dashboard
    restore_functions['alert_channel'] = create_alert_channel
    restore_functions['organization'] = create_org
    restore_functions['user'] = create_user
    restore_functions['snapshot'] = create_snapshot
    restore_functions['annotation'] = create_annotation
    restore_functions['team'] = create_team
    restore_functions['team_member'] = create_team_member
    restore_functions['folder_permission'] = update_folder_permissions
    restore_functions['alert_rule'] = create_alert_rule
    restore_functions['contact_point'] = create_contact_point
    # Restored with X-Disable-Provenance so the policy tree stays editable in the UI
    restore_functions['notification_policys'] = update_notification_policy

    with tempfile.TemporaryDirectory() as tmpdir:
        safe_extract(tar, tmpdir)
        tar.close()
        restore_components(args, settings, restore_functions, tmpdir)


def safe_extract(tar, path):
    """Extract a tar archive, refusing members that escape `path`
    (absolute paths, '..', links pointing outside...)."""
    try:
        # Python 3.12+ and security backports (3.8.17+, 3.9.17+, 3.10.12+, 3.11.4+)
        tar.extractall(path, filter='data')
    except TypeError:
        base = os.path.realpath(path)
        for member in tar.getmembers():
            target = os.path.realpath(os.path.join(base, member.name))
            if os.path.commonpath([base, target]) != base or member.issym() or member.islnk():
                raise Exception('Refusing to extract unsafe archive member: {0}'.format(member.name))
        tar.extractall(path)


def component_to_extension(component, restore_functions):
    """Map a --components entry (e.g. 'dashboards', 'notification-policy') to
    the file extension / restore_functions key (e.g. 'dashboard', 'notification_policys')."""
    component = component.strip().replace('-', '_')
    for candidate in (component[:-1], component, component + 's'):
        if candidate in restore_functions:
            return candidate
    return None


# Components that replace server-side state wholesale: restored only when explicitly
# requested with --components, never by a plain `restore` (backward compatible:
# older archives already contain *.notification_policys files).
EXPLICIT_ONLY_EXTENSIONS = {'notification_policys'}


def restore_components(args, settings, restore_functions, tmpdir):
    arg_components = args.get('--components', [])

    if arg_components:
        # Restore only the components that provided via an argument
        # but must also exist in extracted archive
        for component in arg_components.split(','):
            ext = component_to_extension(component, restore_functions)
            if ext is None:
                print(f'skipping {component}: this component cannot be restored')
                continue
            for file_path in glob(f'{tmpdir}/**/*.{ext}', recursive=True):
                print(f'restoring {component}: {file_path}')
                restore_functions[ext](args, settings, file_path)
    else:
        # Restore every component included in extracted archive
        for ext in restore_functions.keys():
            if ext in EXPLICIT_ONLY_EXTENSIONS:
                if glob(f'{tmpdir}/**/*.{ext}', recursive=True):
                    print(f'skipping {ext}: it replaces the whole tree on the target, '
                          f'restore it explicitly with --components=notification-policy')
                continue
            for file_path in glob(f'{tmpdir}/**/*.{ext}', recursive=True):
                print(f'restoring {ext}: {file_path}')
                restore_functions[ext](args, settings, file_path)
