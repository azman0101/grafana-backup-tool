from grafana_backup.azure_common import get_blob_service_client


def main(args, settings):
    azure_storage_container_name = settings.get('AZURE_STORAGE_CONTAINER_NAME')

    backup_dir = settings.get('BACKUP_DIR')
    timestamp = settings.get('TIMESTAMP')

    azure_file_name = '{0}.tar.gz'.format(timestamp)
    archive_file = '{0}/{1}'.format(backup_dir, azure_file_name)

    try:
        blob_service_client = get_blob_service_client(settings)
        container_client = blob_service_client.get_blob_client(container=azure_storage_container_name, blob=azure_file_name)
        with open(archive_file, 'rb') as data:
            container_client.upload_blob(data)
        print("Upload to Azure Storage was successful")
    except FileNotFoundError:  # noqa: F821
        print("The file was not found")
        return False
    except Exception as e:
        print(str(e))
        return False

    return True
