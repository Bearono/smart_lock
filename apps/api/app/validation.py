"""Small request validators shared by routes; validation never writes data."""

from werkzeug.exceptions import BadRequest


def valid_row_id(value):
    return type(value) is int and 0 < value <= 2**63 - 1


def pagination(args, *, size_key="per_page", default=10):
    page = max(1, args.get("page", 1, type=int))
    size = min(100, max(1, args.get(size_key, default, type=int)))
    # SQLite binds OFFSET as a signed 64-bit integer.
    if (page - 1) * size > 2**63 - 1:
        raise BadRequest("Page number out of range")
    return page, size


def text_field(data, name, *, maximum=128, required=True):
    value = data.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise BadRequest(f"{name} must be a non-empty string of at most {maximum} characters")
    return value


def totp_code(data, name="code"):
    value = text_field(data, name, maximum=6)
    if len(value) != 6 or not value.isascii() or not value.isdigit():
        raise BadRequest(f"{name} must contain six ASCII digits")
    return value


def validate_password(value):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) < 12
        or len(value.encode("utf-8")) > 72
    ):
        raise BadRequest(
            "A non-blank password of at least 12 characters and at most 72 bytes is required"
        )
    return value


def validate_username(value):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 80
        or len(f"template_{value}.npy".encode("utf-8")) > 255
        or value != value.strip()
        or value.endswith(".")
        or value in (".", "..")
        or any(ord(c) < 32 or c in '/\\:*?"<>|' for c in value)
    ):
        raise BadRequest("Invalid username or template name")
    return value
