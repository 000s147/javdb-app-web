import hashlib
import hmac
import json
import os
import secrets
import string
import threading
import time
import urllib.parse
import uuid
from typing import Optional

import requests
import config as cfg
from utils import show_log


API_V2_KEY_ID = "zgderkluz0"
API_V2_HMAC_KEY = (
    "e1184d85e8e82e466ecc6d6932462eeae0ef6856f15288222234d107b1f812b6"
)
API_V2_NONCE_LEN = 24
API_V2_UA = "Dart/3.14 (dart:io)"


def _random_nonce(length: int = API_V2_NONCE_LEN) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _v2_canonical(
    method: str,
    api_path: str,
    query: str,
    body: bytes,
    ts: str,
    nonce: str,
    last_id: str,
) -> str:
    body_hash = hashlib.sha256(body or b"").hexdigest()
    return "\n".join([
        "JD2",
        method.upper(),
        api_path,
        query or "",
        body_hash,
        ts,
        nonce,
        last_id,
    ])


def _v2_sign(secret: str, canonical: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


class JavClient:
    API = f"https://{cfg.API_HOST}/api"

    def __init__(self):
        self.token: Optional[str] = None
        self._device_lock = threading.Lock()
        self._device_cache: Optional[dict] = None

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": API_V2_UA,
            "Accept-Language": "zh-TW",
            "Host": cfg.API_HOST,
        })

        self._load_token()
        # 启动时尝试加载或注册 v2 设备凭据（失败不阻塞实例化，首次请求时还会重试）
        try:
            self._ensure_device()
        except Exception as e:
            show_log(f"⚠️ 初始化 v2 设备凭据暂未成功，将在首次请求时重试: {e}")

    def _load_token(self):
        if os.path.exists(cfg.TOKEN_FILE):
            with open(cfg.TOKEN_FILE, "r", encoding="utf-8") as f:
                self.token = json.load(f).get("token")

    def _save_token(self):
        with open(cfg.TOKEN_FILE, "w", encoding="utf-8") as f:
            json.dump({"token": self.token}, f)

    def _device_file_path(self) -> str:
        return getattr(
            cfg,
            "DEVICE_FILE",
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "javdb_device.json"),
        )

    def _load_device_file(self) -> Optional[dict]:
        path = self._device_file_path()
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        device_id = (data.get("device_id") or "").strip()
        device_secret = (data.get("device_secret") or "").strip()
        if not device_id or not device_secret:
            return None
        return {
            "device_id": device_id,
            "device_secret": device_secret,
            "server_time": data.get("server_time"),
        }

    def _save_device_file(self, device: dict):
        path = self._device_file_path()
        directory = os.path.dirname(path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(device, f, ensure_ascii=False, indent=2)

    def _register_device(self) -> dict:
        """POST /api/v2/devices 注册新的 v2 设备凭据"""
        ts = str(int(time.time()))
        nonce = _random_nonce()
        body = json.dumps(
            {
                "platform": "android",
                "app_version": "official",
                "app_version_number": getattr(cfg, "APP_VERSION", "1.9.44"),
            },
            separators=(",", ":"),
        ).encode("utf-8")

        api_path = "/api/v2/devices"
        canonical = _v2_canonical("POST", api_path, "", body, ts, nonce, API_V2_KEY_ID)
        headers = {
            "User-Agent": API_V2_UA,
            "Accept-Language": "zh-TW",
            "Host": cfg.API_HOST,
            "Content-Type": "application/json",
            "X-JD-Key": API_V2_KEY_ID,
            "X-JD-Ts": ts,
            "X-JD-Nonce": nonce,
            "X-JD-Sign": _v2_sign(API_V2_HMAC_KEY, canonical),
        }

        url = f"https://{cfg.API_HOST}{api_path}"
        r = self.session.post(url, data=body, headers=headers, timeout=15)
        r.raise_for_status()
        envelope = r.json()
        if not envelope.get("success"):
            raise RuntimeError(
                f"设备注册失败: {envelope.get('action') or ''} {envelope.get('message') or ''}"
            )

        data = envelope.get("data") or {}
        device_id = (data.get("device_id") or "").strip()
        device_secret = (data.get("device_secret") or "").strip()
        if not device_id or not device_secret:
            raise RuntimeError("设备注册响应缺少 device_id / device_secret")

        device = {
            "device_id": device_id,
            "device_secret": device_secret,
            "server_time": data.get("server_time"),
        }
        self._save_device_file(device)
        return device

    def _ensure_device(self, force_refresh: bool = False) -> dict:
        """获取 v2 设备凭据：内存缓存 -> 本地文件 -> 自动注册"""
        with self._device_lock:
            if self._device_cache and not force_refresh:
                return self._device_cache
            if not force_refresh:
                cached = self._load_device_file()
                if cached:
                    self._device_cache = cached
                    return cached
            device = self._register_device()
            self._device_cache = device
            return device

    @staticmethod
    def _build_query_string(params: Optional[dict]) -> str:
        if not params:
            return ""
        return "&".join(
            f"{k}={urllib.parse.quote(str(v), safe='')}"
            for k, v in params.items()
            if v is not None
        )

    @staticmethod
    def _extract_body_bytes(kwargs: dict, headers: dict) -> bytes:
        """
        提取实际发送的 body 字节用于 SHA256 计算，并确保后续 requests 发送完全一致的字节流
        """
        if "data" in kwargs and kwargs["data"] is not None:
            raw = kwargs["data"]
            if isinstance(raw, bytes):
                return raw
            if isinstance(raw, str):
                b = raw.encode("utf-8")
                kwargs["data"] = b
                return b
            if isinstance(raw, dict):
                encoded = urllib.parse.urlencode(raw).encode("utf-8")
                kwargs["data"] = encoded
                headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
                return encoded

        if "json" in kwargs and kwargs["json"] is not None:
            b = json.dumps(
                kwargs.pop("json"),
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
            kwargs["data"] = b
            headers.setdefault("Content-Type", "application/json")
            return b

        return b""


    def _build_v2_headers(
        self,
        method: str,
        path: str,
        qs: str,
        body: bytes,
        include_auth: bool = True,
        extra_headers: Optional[dict] = None,
    ) -> dict:
        device = self._ensure_device()
        ts = str(int(time.time()))
        nonce = _random_nonce()
        api_path = path if path.startswith("/api") else f"/api{path}"
        canonical = _v2_canonical(
            method=method,
            api_path=api_path,
            query=qs,
            body=body,
            ts=ts,
            nonce=nonce,
            last_id=device["device_id"],
        )

        headers = {
            "User-Agent": API_V2_UA,
            "Accept-Language": "zh-TW",
            "Host": cfg.API_HOST,
            "X-JD-Device": device["device_id"],
            "X-JD-Ts": ts,
            "X-JD-Nonce": nonce,
            "X-JD-Sign": _v2_sign(device["device_secret"], canonical),
        }
        if include_auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if extra_headers:
            headers.update(extra_headers)
        return headers

    def _request(self, method: str, path: str, require_auth: bool = True, **kwargs):
        """
        统一的请求核心逻辑：处理 v2 设备签名、设备过期重注册、Token 验证及网络重试
        """
        max_retries = 3
        raw_params = kwargs.pop("params", None)
        qs = self._build_query_string(raw_params)
        url = f"{self.API}{path}" + (f"?{qs}" if qs else "")
        kwargs.setdefault("timeout", 15)

        user_extra_headers = dict(kwargs.pop("headers", None) or {})
        body_bytes = self._extract_body_bytes(kwargs, user_extra_headers)
        device_refreshed = False

        for attempt in range(max_retries):
            try:
                # 1. 需要登录的接口若无 token，直接提示前往登录
                if require_auth and not self.token:
                    raise RuntimeError("尚未登录，请先前往 /login 登录")

                # 2. 每次尝试都使用当前时间戳与新 nonce 生成 v2 签名头
                device = self._ensure_device()
                ts = str(int(time.time()))
                nonce = _random_nonce()
                api_path = path if path.startswith("/api") else f"/api{path}"
                canonical = _v2_canonical(
                    method=method,
                    api_path=api_path,
                    query=qs,
                    body=body_bytes,
                    ts=ts,
                    nonce=nonce,
                    last_id=device["device_id"],
                )

                req_headers = {
                    "User-Agent": API_V2_UA,
                    "Accept-Language": "zh-TW",
                    "Host": cfg.API_HOST,
                    "X-JD-Device": device["device_id"],
                    "X-JD-Ts": ts,
                    "X-JD-Nonce": nonce,
                    "X-JD-Sign": _v2_sign(device["device_secret"], canonical),
                }
                if require_auth and self.token:
                    req_headers["Authorization"] = f"Bearer {self.token}"
                if user_extra_headers:
                    req_headers.update(user_extra_headers)

                show_log(f"[{method}] request url: {url}")
                # show_log(
                #     "[V2_DEBUG] "
                #     f"X-JD-Device={req_headers.get('X-JD-Device')} | "
                #     f"X-JD-Ts={req_headers.get('X-JD-Ts')} | "
                #     f"X-JD-Nonce={req_headers.get('X-JD-Nonce')} | "
                #     f"X-JD-Sign={req_headers.get('X-JD-Sign')} | "
                #     f"canonical={canonical!r}"
                # )

                # 3. 发送请求
                r = self.session.request(method, url, headers=req_headers, **kwargs)

                # 4. 尝试解析 JSON
                try:
                    data = r.json()
                except ValueError:
                    r.raise_for_status()
                    return r.text

                # show_log(
                #     "[V2_RESP] "
                #     f"status={r.status_code} | "
                #     f"body={json.dumps(data, ensure_ascii=False)}"
                # )

                # 5. 检查设备凭据是否过期或签名失效，自动重新注册一次
                if isinstance(data, dict) and not data.get("success") and not device_refreshed:
                    action = data.get("action") or ""
                    if action in ("DeviceExpired", "InvalidAppKey", "InvalidSignature"):
                        show_log(f"⚠️ 检测到 {action}，正在重新注册 v2 设备并重试")
                        self._ensure_device(force_refresh=True)
                        device_refreshed = True
                        continue

                # 6. 检查用户 Token 是否失效
                is_token_expired = False
                if r.status_code == 401:
                    is_token_expired = True
                elif isinstance(data, dict):
                    if data.get("action") == "JWTVerificationError" or data.get("success") == 0:
                        msg = str(data.get("message", ""))
                        if "登" in msg or "JWT" in msg or "token" in msg:
                            is_token_expired = True

                if is_token_expired and require_auth:
                    show_log("⚠️ 检测到 Token 失效，请重新登录")
                    self.token = None
                    raise RuntimeError("登录已过期，请重新登录")

                # 7. 正常响应
                r.raise_for_status()
                return data

            except requests.exceptions.Timeout as e:
                if attempt < max_retries - 1:
                    wait_time = 2 ** attempt
                    show_log(f"请求超时（{e}），{wait_time}秒后重试 (尝试 {attempt + 1}/{max_retries})")
                    time.sleep(wait_time)
                    continue
                raise

            except requests.exceptions.ConnectionError as e:
                if attempt < max_retries - 1:
                    wait_time = 2 ** attempt
                    show_log(f"连接错误（{e}），{wait_time}秒后重试 (尝试 {attempt + 1}/{max_retries})")
                    time.sleep(wait_time)
                    continue
                raise

            except requests.HTTPError as e:
                if e.response is not None and e.response.status_code >= 500 and attempt < max_retries - 1:
                    wait_time = 2 ** attempt
                    show_log(f"服务端错误 {e.response.status_code}，{wait_time}秒后重试")
                    time.sleep(wait_time)
                    continue
                raise

            except Exception as e:
                show_log(f"请求发生错误: {e}")
                raise

        raise RuntimeError("重试次数已用尽，未成功获取数据")


    def _get(self, path, params=None):
        return self._request("GET", path, params=params)

    def _post(self, path, data=None, json=None, files=None, params=None):
        return self._request("POST", path, data=data, json=json, files=files, params=params)

    def _delete(self, path, data=None, json=None, files=None, params=None):
        return self._request("DELETE", path, data=data, json=json, files=files, params=params)

    def _patch(self, path, data=None, json=None, params=None):
        return self._request("PATCH", path, data=data, json=json, params=params)

    # ================= 业务接口 =================

    def collect_actor(self, actor_id: str, action: str = "collect"):
        """
        收藏或取消收藏演员
        :param action: 'collect' 表示收藏，'uncollect' 表示取消收藏
        """
        return self._post(
            f"/v1/actors/{actor_id}/collect_actions",
            data={"name": action},
        )

    def get_collected_actors(self, req_type: str = "all", page: int = 1, limit: int = 30):
        """
        获取收藏的演员列表
        :param req_type: 'all'(全部), '0'(有码), '1'(无码), '2'(欧美)
        """
        return self._get(
            "/v1/users/collected_actors",
            {
                "type": req_type,
                "page": page,
                "limit": limit,
            },
        )

    def batch_uncollect_actors(self, actor_ids: list):
        """
        批量取消收藏演员
        :param actor_ids: 演员 ID 列表，例如 ['K4W06', 'PQErN']
        """
        ids_str = ",".join(actor_ids)
        return self._delete(
            "/v1/actors/batch_uncollection",
            data={"ids": ids_str},
        )

    def top250(self, page=1, limit=50, req_type="all", type_value=""):
        """获取 Top 250 榜单"""
        return self._get(
            "/v1/movies/top",
            {
                "start_rank": 1,
                "type": req_type,
                "type_value": type_value,
                "ignore_watched": "false",
                "page": page,
                "limit": limit,
            },
        )

    def playback_rankings(self, period="daily", filter_by="all"):
        return self._get(
            "/v1/rankings/playback",
            {
                "period": period,
                "filter_by": filter_by,
            },
        )

    def get_hot_reviews(self, period: str = "latest", page: int = 1, limit: int = 24):
        """获取各周期热门短评"""
        return self._get(
            "/v1/reviews/hotly",
            {
                "period": period,
                "page": page,
                "limit": limit,
            },
        )

    def get_reviews_discover(self):
        """
        新版看短评 - 发现流
        对应后端: GET /api/v1/reviews/discover
        """
        return self._get("/v1/reviews/discover")

    def collect_code(self, code_id: str, action: str = "collect"):
        """
        收藏或取消收藏番号
        :param action: 'collect' 表示收藏，'uncollect' 表示取消收藏
        """
        return self._post(
            f"/v1/codes/{code_id}/collect_actions",
            data={"name": action},
        )

    def get_collected_codes(self, page: int = 1, limit: int = 30):
        """获取收藏的番号列表"""
        return self._get(
            "/v1/users/collected_codes",
            {
                "page": page,
                "limit": limit,
            },
        )

    def collect_series(self, series_id: str, action: str = "collect"):
        """
        收藏或取消收藏系列
        :param action: 'collect' 表示收藏，'uncollect' 表示取消收藏
        """
        return self._post(
            f"/v1/series/{series_id}/collect_actions",
            data={"name": action},
        )

    def get_collected_series(self, page: int = 1, limit: int = 30):
        """获取收藏的系列列表"""
        return self._get(
            "/v1/users/collected_series",
            {
                "page": page,
                "limit": limit,
            },
        )

    def collect_director(self, director_id: str, action: str = "collect"):
        """
        收藏或取消收藏导演
        :param action: 'collect' 表示收藏，'uncollect' 表示取消收藏
        """
        return self._post(
            f"/v1/directors/{director_id}/collect_actions",
            data={"name": action},
        )

    def get_collected_directors(self, req_type: str = "all", page: int = 1, limit: int = 30):
        """获取收藏的导演列表"""
        return self._get(
            "/v1/users/collected_directors",
            {
                "type": req_type,
                "page": page,
                "limit": limit,
            },
        )

    def collect_maker(self, maker_id: str, action: str = "collect"):
        """
        收藏或取消收藏片商
        :param action: 'collect' 表示收藏，'uncollect' 表示取消收藏
        """
        return self._post(
            f"/v1/makers/{maker_id}/collect_actions",
            data={"name": action},
        )

    def get_collected_makers(self, page: int = 1, limit: int = 24):
        """获取收藏的片商列表"""
        return self._get(
            "/v1/users/collected_makers",
            {
                "page": page,
                "limit": limit,
            },
        )

    def lucky_movies(self):
        """手气不错：随机获取一批影片"""
        return self._get("/v1/movies/lucky")

    def get_movie_magnets_v2(self, movie_id: str):
        """获取影片磁力链接（v2，含 ED2K）"""
        return self._get(f"/v2/movies/{movie_id}/magnets")

    def get_reviews_ranking(self, period: str = "weekly", page: int = 1):
        """
        新版看短评 - 排行榜（上周热评 / 月度热评）
        对应后端: GET /api/v1/reviews/ranking?period=weekly&page=1
        """
        return self._get(
            "/v1/reviews/ranking",
            params={
                "period": period,
                "page": page,
            },
        )

    # ================= 登录与验证码 =================

    def get_captcha(self) -> dict:
        """获取登录图形验证码（返回包含 captcha_key、image 等的原始 JSON）"""
        return self._request("POST", "/v1/auth/captcha", require_auth=False)

    def login_with_captcha(
        self,
        username: str,
        password: str,
        captcha_key: str,
        captcha: str,
        device_uuid: Optional[str] = None,
    ) -> dict:
        """使用账号、密码和验证码登录，成功后保存 token"""
        form_data = {
            "username": username,
            "password": password,
            "captcha_key": captcha_key,
            "captcha": captcha,
            "device_uuid": device_uuid or str(uuid.uuid4()),
            "device_name": "ALT-AL10",
            "device_model": "Huawei/ALT-AL10",
            "platform": "android",
            "system_version": "12",
            "app_channel": "official",
            "app_version": "official",
            "app_version_number": getattr(cfg, "APP_VERSION", "1.9.44"),
        }
        data = self._request("POST", "/v1/sessions", require_auth=False, data=form_data)

        token = ((data or {}).get("data") or {}).get("token", "") if isinstance(data, dict) else ""
        if isinstance(data, dict) and data.get("success") == 1 and token:
            self.token = token
            self._save_token()

        return data

