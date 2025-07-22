from datetime import timedelta

def convert_to_mt5_server_time(dt):
    return dt + timedelta(hours=3)
