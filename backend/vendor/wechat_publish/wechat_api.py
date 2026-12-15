"""Calls to the WeChat Official Account API used by the draft workflow."""

import json
import uuid
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class WeChatError(RuntimeError):
    pass


class WeChatResponseUnknown(WeChatError):
    """The API did not return a usable response."""


class WeChatAPI:
    def __init__(self, app_id: str, app_secret: str) -> None:
        result = self._post_json("stable_token", {
            "grant_type": "client_credential",
            "appid": app_id,
            "secret": app_secret,
            "force_refresh": False,
        })
        self.token = self._required(result, "stable_token", "access_token")

    def _post(self, endpoint: str, body: bytes, content_type: str, **params: str) -> dict:
        query = "?" + urlencode(params) if params else ""
        request = Request(
            "https://api.weixin.qq.com/cgi-bin/" + endpoint + query,
            data=body,
            headers={"Content-Type": content_type},
        )
        try:
            with urlopen(request, timeout=40) as response:
                result = json.load(response)
        except HTTPError as error:
            raise WeChatResponseUnknown(f"{endpoint}: HTTP {error.code}") from None
        except (URLError, OSError, HTTPException, ValueError) as error:
            raise WeChatResponseUnknown(f"{endpoint}: 响应读取失败（{type(error).__name__}）") from None
        if not isinstance(result, dict):
            raise WeChatResponseUnknown(f"{endpoint}: 微信返回了非预期的数据")
        if result.get("errcode"):
            message = str(result.get("errmsg", ""))
            if hasattr(self, "token"):
                message = message.replace(self.token, "<redacted>")
            raise WeChatError(f"{endpoint}: 微信错误 {result['errcode']} {message}")
        return result

    def _post_json(self, endpoint: str, data: dict, **params: str) -> dict:
        return self._post(
            endpoint, json.dumps(data, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8", **params,
        )

    @staticmethod
    def _required(result: dict, endpoint: str, key: str) -> str:
        value = result.get(key)
        if not isinstance(value, str) or not value:
            raise WeChatResponseUnknown(f"{endpoint}: 微信响应缺少 {key}")
        return value

    def _upload(self, endpoint: str, image: tuple[bytes, str], **params: str) -> dict:
        data, mime = image
        name = "image.png" if mime == "image/png" else "image.jpg"
        boundary = uuid.uuid4().hex
        header = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="media"; filename="{name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("ascii")
        body = header + data + f"\r\n--{boundary}--\r\n".encode("ascii")
        return self._post(
            endpoint, body, f"multipart/form-data; boundary={boundary}",
            access_token=self.token, **params,
        )

    def upload_body_image(self, image: tuple[bytes, str]) -> str:
        endpoint = "media/uploadimg"
        return self._required(self._upload(endpoint, image), endpoint, "url")

    def upload_cover(self, image: tuple[bytes, str]) -> str:
        endpoint = "material/add_material"
        return self._required(self._upload(endpoint, image, type="image"), endpoint, "media_id")

    def add_draft(self, article: dict) -> str:
        endpoint = "draft/add"
        result = self._post_json(endpoint, {"articles": [article]}, access_token=self.token)
        return self._required(result, endpoint, "media_id")

    def get_draft(self, media_id: str) -> dict:
        return self._post_json("draft/get", {"media_id": media_id}, access_token=self.token)
