from azure.storage.blob import BlobServiceClient


def get_blob_service_client(settings):
    """Build a BlobServiceClient from a connection string, or, when none is set,
    from AZURE_STORAGE_ACCOUNT_URL + DefaultAzureCredential (managed identity,
    workload identity, az login, environment credentials...)."""
    connection_string = settings.get('AZURE_STORAGE_CONNECTION_STRING')
    if connection_string:
        return BlobServiceClient.from_connection_string(connection_string)

    account_url = settings.get('AZURE_STORAGE_ACCOUNT_URL')
    if not account_url:
        raise ValueError('Set AZURE_STORAGE_CONNECTION_STRING or AZURE_STORAGE_ACCOUNT_URL')

    # Imported lazily: only needed for credential-less (identity based) auth
    from azure.identity import DefaultAzureCredential
    print('Azure Storage connection string is not set, authenticating with DefaultAzureCredential')
    return BlobServiceClient(account_url=account_url, credential=DefaultAzureCredential())
