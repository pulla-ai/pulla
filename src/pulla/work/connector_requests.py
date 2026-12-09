"""Host-side signing and multipart encoding for isolated connector scripts."""
import base64
import hashlib
import hmac
import re
import secrets

from pulla.work import connector_files as originals


def sign(key, message, algo, encoding):
    if not key:
        raise ValueError("凭证槽缺少签名字段")
    key, message = str(key).encode(), str(message).encode()
    if algo in ("hmac-sha256", "hmac-sha1", "hmac-sha512"):
        digest = hmac.digest(key, message, algo.removeprefix("hmac-"))
    elif algo == "rsa-sha256":
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        from cryptography.exceptions import UnsupportedAlgorithm
        try:
            private = serialization.load_pem_private_key(key, password=None)
            if not isinstance(private, rsa.RSAPrivateKey):
                raise ValueError
            digest = private.sign(message, padding.PKCS1v15(), hashes.SHA256())
        except (TypeError, ValueError, UnsupportedAlgorithm):
            raise ValueError("RSA-SHA256 需要有效的未加密 RSA PEM 私钥") from None
    elif algo in ("md5-suffix", "md5-prefix", "sha256-suffix", "sha256-prefix"):
        algorithm, position = algo.split("-")
        digest = hashlib.new(algorithm, key + message if position == "prefix" else message + key).digest()
    else:
        raise ValueError("不支持的签名算法")
    if encoding == "hex":
        return digest.hex()
    if encoding == "HEX":
        return digest.hex().upper()
    if encoding in ("base64", "base64url"):
        encoder = base64.b64encode if encoding == "base64" else base64.urlsafe_b64encode
        return encoder(digest).decode("ascii")
    raise ValueError("不支持的签名编码")


def multipart(files, data, read):
    if not isinstance(files, dict) or not 1 <= len(files) <= originals.MAX_FILES or not isinstance(data, dict):
        raise ValueError("multipart 需要 1–20 个文件字段及文本字段对象")
    boundary = "pulla-" + secrets.token_hex(24)
    body = bytearray()
    uploads = []
    def append(field, value, name=None, mime=None):
        if not isinstance(field, str) or not field or re.search(r'[\x00-\x1f\x7f"\\]', field):
            raise ValueError("表单字段名无效")
        header = f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"'
        if name:
            quoted = name.replace('"', '%22')
            header += f'; filename="{quoted}"\r\nContent-Type: {mime}'
        body.extend((header + "\r\n\r\n").encode())
        body.extend(value)
        body.extend(b"\r\n")
        if len(body) > originals.MAX_TOTAL_BYTES:
            raise ValueError("multipart 请求体超过 64 MiB")
    for field, value in data.items():
        if not isinstance(value, str):
            raise ValueError("multipart 文本字段必须是字符串")
        append(field, value.encode())
    for field, item in files.items():
        if not isinstance(item, dict) or len({"slot", "content_base64", "content_text"} & item.keys()) != 1:
            raise ValueError("每个上传文件需要一个文件来源")
        name = originals.filename(item.get("filename"))
        if "slot" in item:
            raw = read(item["slot"], name)
        elif "content_text" in item and isinstance(item["content_text"], str):
            raw = item["content_text"].encode()
        else:
            raw = originals.decode(item.get("content_base64"))
        append(field, originals.check_size(raw), name, originals.mime(item.get("content_type"), name))
        uploads.append({"field": field, "filename": name, "size": len(raw)})
    body.extend(f"--{boundary}--\r\n".encode())
    return bytes(body), f"multipart/form-data; boundary={boundary}", {"fields": list(data), "files": uploads}
