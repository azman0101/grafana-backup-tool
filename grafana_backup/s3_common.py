import boto3


def get_boto_session(settings) -> boto3.Session:
    return boto3.Session(
        aws_access_key_id=settings.get("AWS_ACCESS_KEY_ID") or None,
        aws_secret_access_key=settings.get("AWS_SECRET_ACCESS_KEY") or None,
        aws_session_token=settings.get("AWS_SESSION_TOKEN") or None,
        region_name=settings.get("AWS_DEFAULT_REGION") or None,
    )


def get_s3_resource(settings):
    session = get_boto_session(settings)
    aws_endpoint_url = settings.get("AWS_ENDPOINT_URL")
    s3 = session.resource(
        service_name="s3",
        endpoint_url=aws_endpoint_url,
    )
    return s3


def get_s3_object(settings, s3_file_name):
    aws_s3_bucket_name = settings.get('AWS_S3_BUCKET_NAME')
    aws_s3_bucket_key = settings.get('AWS_S3_BUCKET_KEY')

    s3 = get_s3_resource(settings)
    s3_object = s3.Object(aws_s3_bucket_name,
                          '{0}/{1}'.format(aws_s3_bucket_key, s3_file_name))

    return s3_object
