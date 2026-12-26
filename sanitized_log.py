from privacy import redact_secrets


def _sanitize(message):
    if message is None:
        return ""
    return redact_secrets(str(message)).replace("\r", " ").replace("\n", " ")


def log_info(message):
    print(_sanitize(message))


def log_error(message):
    print(_sanitize(message))
