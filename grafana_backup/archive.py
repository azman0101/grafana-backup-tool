from glob import glob
import os
import tarfile
import shutil
import tempfile


def main(args, settings):
    backup_dir = settings.get('BACKUP_DIR')
    timestamp = settings.get('TIMESTAMP')

    archive_file = '{0}/{1}.tar.gz'.format(backup_dir, timestamp)
    backup_files = list()

    for folder_name in ['folders', 'datasources', 'dashboards', 'alert_channels', 'organizations', 'users', 'snapshots',
                        'dashboard_versions', 'annotations', 'library-elements', 'teams', 'team_members', 'alert_rules', 'contact_points', 'notification_policies']:
        backup_path = '{0}/{1}/{2}'.format(backup_dir, folder_name, timestamp)

        for file_path in glob(backup_path):
            print('backup {0} at: {1}'.format(folder_name, file_path))
            backup_files.append(file_path)

    # Write to a temporary file next to the final archive (same filesystem), and only
    # publish it with an atomic rename once it is complete and closed. Source
    # directories are removed last: any failure leaves the sources and any previous
    # archive with the same name untouched.
    fd, tmp_archive = tempfile.mkstemp(prefix='.{0}.'.format(timestamp), suffix='.tar.gz.part', dir=backup_dir)
    os.close(fd)
    # mkstemp creates 0600 files: keep the usual umask-based permissions of the archive
    umask = os.umask(0)
    os.umask(umask)
    os.chmod(tmp_archive, 0o666 & ~umask)
    try:
        with tarfile.open(tmp_archive, "w:gz") as tar:
            for file_path in backup_files:
                tar.add(file_path)
        os.replace(tmp_archive, archive_file)
    except BaseException:
        if os.path.exists(tmp_archive):
            os.remove(tmp_archive)
        raise

    for file_path in backup_files:
        # Only remove this run's directory, not earlier --no-archive runs
        shutil.rmtree(file_path)
        parent = os.path.dirname(os.path.abspath(file_path))
        if not os.listdir(parent):
            os.rmdir(parent)
    print('\ncreated archive at: {0}'.format(archive_file))
