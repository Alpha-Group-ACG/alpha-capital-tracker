import boto3
from botocore.exceptions import ClientError

def get_secret(secret_name, region_name, access_key_id, secret_access_key):
        # Create a Secrets Manager client
        session = boto3.Session(
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
        )
        client = session.client(
            service_name='secretsmanager',
            region_name=region_name
        )

        try:
            get_secret_value_response = client.get_secret_value(
                SecretId=secret_name
            )
        except ClientError as e:
            raise e

        return get_secret_value_response['SecretString']
    