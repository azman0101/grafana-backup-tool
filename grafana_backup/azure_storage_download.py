from grafana_backup.azure_common import get_blob_service_client
import io


def main(args, settings):
    arg_archive_file = args.get('<archive_file>', None)

    azure_storage_container_name = settings.get('AZURE_STORAGE_CONTAINER_NAME')

    try:
        blob_service_client = get_blob_service_client(settings)
        container_client = blob_service_client.get_blob_client(container=azure_storage_container_name, blob=arg_archive_file)
        azure_storage_bytes = container_client.download_blob().readall()
        azure_storage_data = io.BytesIO(azure_storage_bytes)
        print("Download from Azure Storage was successful")
    except Exception as e:
        print(str(e))
        return False

    return azure_storage_data
