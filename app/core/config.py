"""配置模块：pydantic-settings 类型化配置。

来源优先级：OS 环境变量 > 项目根目录 .env 文件 > 内置默认值。
约定：
- 数据源与通知渠道"填了凭证即启用，留空即停用"（enabled 由凭证推导，见各配置模型）；
- 环境变量留空（空字符串）视为未设置，使用默认值，与旧版行为一致。
"""

import json
import logging
from functools import cached_property
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent.parent
log = logging.getLogger("config")


def _parse_public_url(raw: str) -> Optional[tuple[str, str]]:
    """解析公开基地址，返回 (归一化 origin, 去除尾斜杠的完整 base_url)；非法或非 http(s) 返回 None。"""
    candidate = (raw or "").strip().rstrip("/")
    if not candidate:
        return None
    parsed = urlsplit(candidate)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    host = parsed.hostname.lower()
    host_part = f"[{host}]" if ":" in host else host
    default_port = 80 if scheme == "http" else 443
    origin = f"{scheme}://{host_part}" if port is None or port == default_port else f"{scheme}://{host_part}:{port}"
    return origin, candidate


# 内置兜底规则：AI 未启用或判定失败时使用（同一条规则内所有正则全部命中才触发）。
# 如需自定义，设置环境变量 MONITOR_RULES_JSON（结构与此处一致）覆盖。
DEFAULT_RULES: list[dict] = [
    {
        "name": "全球重置·英文",
        "enabled": True,
        "all_patterns": [
            r"reset(?:ted|ting|s)?\b",
            r"(?:usage|rate)[ _-]?limits?|\busages?\b",
            r"\b(?:paid|paying|subscri\w*|everyone|all|global\w*|codex|chatgpt|we|our)\b",
        ],
    },
    {
        "name": "全球重置·中文",
        "enabled": True,
        "all_patterns": [
            r"重置",
            r"用量|限额|额度|付费|订阅|全球",
        ],
    },
    {
        # 宽松兜底：如 "I will reset usage limits this evening"（预告式，无受众词）；
        # 也覆盖只说 "a reset" 不提限额的公告式措辞（"a reset is also landing by midnight today"）。
        # \ba\s+reset 要求冠词紧贴，避免 "factory reset"/"via reset" 这类非公告用法误报。
        # 简写公告会省略限额词：如 "Global reset by EOD"、"Put the reset in the bag. All propagated."；
        # 只补明确短语，不放宽成单独的 reset，避免 "Day 6/ Reset" 这类含义不明确的帖子直接触发。
        "name": "全球重置·英文·宽",
        "enabled": True,
        "all_patterns": [
            r"reset(?:ted|ting|s)?\b",
            r"(?:usage|rate)[ _-]?limits?|\ba\s+reset\b|\bglobal\s+reset\b|\bput\s+the\s+reset\s+in\s+the\s+bag\b",
        ],
    },
    {
        # 订阅停售/暂停类公告：如 "we're pausing subscriptions to our $200 Pro plan"。
        # 动作词与对象词双条件，避免日常推文里单个词误报。
        "name": "订阅暂停·英文",
        "enabled": True,
        "all_patterns": [
            r"\b(?:paus\w+|suspend\w*|halt(?:ed|ing|s)?|stop(?:s|ped|ping)?|clos(?:e|es|ed|ing)|on\s+hold|no\s+longer)\b",
            r"\bsubscri\w*|\bsign[- ]?ups?\b|\bsign(?:ing)?\s+up\b",
        ],
    },
    {
        # 订阅恢复/重开类公告：如 "Pro subscriptions are back"。
        # 恢复时机比暂停更难等，动作词放宽（back/again）：误报代价只是一次推送，漏报代价是错过恢复。
        "name": "订阅恢复·英文",
        "enabled": True,
        "all_patterns": [
            r"re-?open\w*|resum\w*|unpaus\w*|\b(?:is|are|was|were)\s+back\b|[’\']s\s+back\b|bring\w*\s+back\b|\bnow\s+(?:live|available|open)\b|\bagain\b",
            r"\bsubscri\w*|\bsign[- ]?ups?\b|\bsign(?:ing)?\s+up\b|\bpro\b",
        ],
    },
]


class RuleConfig(BaseModel):
    """单条命中规则。"""

    name: Optional[str] = None
    enabled: bool = True
    all_patterns: list[str] = Field(default_factory=list)


class MatcherConfig(BaseModel):
    rules: list[RuleConfig] = Field(default_factory=lambda: [RuleConfig(**r) for r in DEFAULT_RULES])


class ServiceConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8730


class AiConfig(BaseModel):
    """AI 服务配置：填了所选厂商的 API Key 即启用（公告主判定 + AI 优先翻译）。

    厂商默认模型 / 接口地址的注册表在 integrations/ai，这里只承载用户配置的原始值。
    """

    provider: str = "deepseek"
    api_key: str = ""
    model: str = ""  # 留空用厂商默认模型
    base_url: str = ""  # 留空用官方接口地址（走中转网关时覆盖）
    review: bool = True  # 沿用配置名：开启时每帖由 AI 主判定，关闭时规则兜底
    timeout: int = 60

    @property
    def enabled(self) -> bool:
        return bool(self.api_key.strip())


class TwitterapiIoConfig(BaseModel):
    """twitterapi.io 数据源：填了 API Key 即启用。"""

    api_key: str = ""
    # 接口默认只返回主贴；回复监控默认关闭（RSSHub 带回复路由被上游反爬拦成空 feed，
    # 见 AGENTS.md 已知取舍），显式 MONITOR_INCLUDE_REPLIES=true 才一并监控
    include_replies: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.api_key.strip())


class RsshubConfig(BaseModel):
    """RSSHub 数据源：填了实例地址即启用。"""

    base_url: str = ""
    route: str = "twitter/user"
    access_key: str = ""
    # twitter/user 路由默认排除回复，开启时在路由末段追加 includeReplies=true
    include_replies: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.base_url.strip())


class SourcesConfig(BaseModel):
    twitterapi_io: TwitterapiIoConfig = TwitterapiIoConfig()
    rsshub: RsshubConfig = RsshubConfig()


class WebhookNotifierConfig(BaseModel):
    """webhook 型通知渠道基类：填了 webhook 即启用。"""

    webhook: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.webhook.strip())


class FeishuConfig(WebhookNotifierConfig):
    pass


class DingtalkConfig(WebhookNotifierConfig):
    pass


class WecomConfig(WebhookNotifierConfig):
    pass


class BarkConfig(BaseModel):
    server_url: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.server_url.strip())


class TelegramConfig(BaseModel):
    bot_token: str = ""
    chat_id: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token.strip()) and bool(self.chat_id.strip())


class NotifiersConfig(BaseModel):
    feishu: FeishuConfig = FeishuConfig()
    dingtalk: DingtalkConfig = DingtalkConfig()
    wecom: WecomConfig = WecomConfig()
    bark: BarkConfig = BarkConfig()
    telegram: TelegramConfig = TelegramConfig()


class Settings(BaseSettings):
    """全量配置。字段名即环境变量名的小写形式，pydantic-settings 自动映射（大小写不敏感）。"""

    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # -- 服务 --
    monitor_env: str = "production"
    monitor_site_name: str = "Codex Reset Monitor"
    # 头像镜像前缀：墙内部署时浏览器直连 pbs.twimg.com 不可达，配置后前端把头像原图 URL
    # 编码拼到该前缀后（如 https://wsrv.nl/?url=）；留空=直连原图
    monitor_avatar_mirror: str = ""
    monitor_host: str = "127.0.0.1"
    monitor_port: int = Field(default=8730, ge=1, le=65535)
    monitor_accounts: str = "thsottiaux"
    # 默认不监控回复：RSSHub 带回复路由被 X 反爬拦成空 feed（AGENTS.md 已知取舍），显式 true 才开启
    monitor_include_replies: bool = False
    monitor_poll_interval: int = 5
    monitor_lookback_hours: int = 24
    monitor_notify_lang: str = "zh"
    monitor_rules_json: Optional[str] = None
    # 登录鉴权（JWT）：MONITOR_ADMIN_PASSWORD 留空=整体关闭（匿名只读，全放行）；配置后写操作需登录
    monitor_admin_user: str = "admin"
    monitor_admin_password: str = ""
    monitor_jwt_secret: str = ""  # 留空则从管理员口令派生稳定密钥（重启不掉 token，改口令即全量失效）
    monitor_token_expire_hours: int = 24
    monitor_public_url: str = ""
    # 数据源自告警：连续 N 轮检查失败后经通知渠道告警（0=关闭）；告警未恢复时每隔多少分钟重发（0=不重发）
    monitor_source_alert_threshold: int = 3
    monitor_source_alert_repeat_minutes: int = 60
    # 推文保留：未命中随窗口滚动清理，命中延长保留供节奏统计采样（重置节奏卡需要更长的样本）
    monitor_tweet_retention_days: int = 30
    monitor_hit_retention_days: int = 180
    # 共用现有库调试时关闭启动清理，避免页面验收顺带删除历史；正式启动仍按保留期维护。
    monitor_cleanup_on_startup: bool = True
    # 访客订阅独立于管理员自用通知；缺省关闭，配置不全时不得请求权限或接收订阅。
    monitor_public_subscriptions: bool = False
    monitor_public_base_url: str = ""
    monitor_subscription_secret: str = ""
    monitor_smtp_host: str = ""
    monitor_smtp_port: int = Field(default=587, ge=1, le=65535)
    monitor_smtp_user: str = ""
    monitor_smtp_password: str = ""
    monitor_smtp_from: str = ""
    monitor_smtp_starttls: bool = True
    monitor_smtp_ssl: bool = False
    monitor_vapid_public_key: str = ""
    monitor_vapid_private_key: str = ""
    monitor_vapid_subject: str = ""

    demo: bool = False

    # -- 数据源凭证（填了即启用） --
    twitterapi_io_key: str = ""
    rsshub_base_url: str = ""
    rsshub_route: str = "twitter/user"
    rsshub_access_key: str = ""

    # -- 通知渠道凭证（填了即启用） --
    feishu_webhook: str = ""
    dingtalk_webhook: str = ""
    wecom_webhook: str = ""
    bark_url: str = ""
    tg_bot_token: str = ""
    tg_chat_id: str = ""

    # -- AI 能力（翻译 + 公告主判定；填所选厂商的 Key 即启用） --
    monitor_ai_provider: str = "deepseek"  # deepseek / openai / anthropic / glm
    deepseek_api_key: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    glm_api_key: str = ""
    monitor_ai_model: str = ""  # 留空用所选厂商默认模型
    monitor_ai_base_url: str = ""  # 留空用官方接口地址，中转网关时覆盖
    monitor_ai_review: bool = True  # AI 公告主判定（沿用旧配置名；未配置或关闭时规则兜底）
    monitor_ai_forecast: bool = True  # AI 时间分析独立开关；读接口只消费缓存
    monitor_ai_timeout: int = 60

    @model_validator(mode="before")
    @classmethod
    def _drop_empty_env(cls, values):
        """环境变量为空字符串视为未设置：沿用旧 _env 约定，避免 .env 里的 `VAR=` 覆盖默认值。"""
        if isinstance(values, dict):
            return {k: v for k, v in values.items() if not (isinstance(v, str) and not v.strip())}
        return values

    @field_validator("monitor_env", mode="after")
    @classmethod
    def _normalize_env(cls, v):
        v = (v or "").strip().lower()
        return "debug" if v in ("debug", "dev", "development") else "production"

    @field_validator("monitor_notify_lang", mode="after")
    @classmethod
    def _normalize_lang(cls, v):
        v = (v or "").strip().lower()
        return v if v in ("zh", "en") else "zh"

    @field_validator(
        "monitor_poll_interval",
        "monitor_lookback_hours",
        "monitor_token_expire_hours",
        "monitor_ai_timeout",
        mode="after",
    )
    @classmethod
    def _positive(cls, v):
        return max(1, int(v))

    @field_validator("monitor_source_alert_threshold", "monitor_source_alert_repeat_minutes", mode="after")
    @classmethod
    def _non_negative(cls, v):
        # 0 有语义（关闭告警 / 不重发），不能被 _positive 的下限 1 吞掉
        return max(0, int(v))

    @field_validator("monitor_tweet_retention_days", "monitor_hit_retention_days", mode="after")
    @classmethod
    def _retention_positive(cls, v):
        # 保留期没有"关闭"语义，0 会退化成"全删"，钳到至少 1 天
        return max(1, int(v))

    # ---- 派生视图：与旧版 load_config() 返回的 dict 键一一对应 ----

    @property
    def env_mode(self) -> str:
        return self.monitor_env

    @property
    def debug(self) -> bool:
        return self.env_mode == "debug"

    @property
    def access_protected(self) -> bool:
        """鉴权是否启用（面板展示字段沿用旧名，语义 = 需要登录才能操作）。"""
        return self.auth_enabled

    @property
    def auth_enabled(self) -> bool:
        return bool(self.monitor_admin_password.strip())

    @cached_property
    def jwt_secret(self) -> str:
        """JWT 签名密钥：显式配置优先；否则从管理员口令派生稳定密钥（换口令即全量失效）。"""
        explicit = self.monitor_jwt_secret.strip()
        if explicit:
            return explicit
        import hashlib

        return hashlib.sha256(f"jwt:{self.monitor_admin_user}:{self.monitor_admin_password}".encode()).hexdigest()

    @property
    def docs_enabled(self) -> bool:
        return self.debug

    @property
    def site_name(self) -> str:
        return self.monitor_site_name

    @property
    def avatar_mirror(self) -> str:
        return self.monitor_avatar_mirror.strip()

    def public_origins(self) -> set[str]:
        """返回已配置的合法公开来源集合（归一化 scheme://host[:port]），供反代场景 Origin 白名单复用。"""
        origins: set[str] = set()
        for raw in (self.monitor_public_base_url, self.monitor_public_url):
            parsed = _parse_public_url(raw)
            if parsed is not None:
                origins.add(parsed[0])
        return origins

    def preferred_public_base_url(self) -> str:
        """优先返回合法的公开基地址（monitor_public_base_url 优先于 monitor_public_url），未配置返回空串。"""
        for raw in (self.monitor_public_base_url, self.monitor_public_url):
            parsed = _parse_public_url(raw)
            if parsed is not None:
                return parsed[1]
        return ""

    @property
    def config_file(self) -> str:
        return ".env" if (ROOT / ".env").exists() else "环境变量（未创建 .env）"

    @property
    def accounts(self) -> list[str]:
        parsed = [a.strip().lstrip("@") for a in self.monitor_accounts.split(",") if a.strip()]
        return parsed or ["thsottiaux"]

    @property
    def poll_interval_minutes(self) -> int:
        return self.monitor_poll_interval

    @property
    def lookback_hours(self) -> int:
        return self.monitor_lookback_hours

    @property
    def source_alert_threshold(self) -> int:
        return self.monitor_source_alert_threshold

    @property
    def source_alert_repeat_minutes(self) -> int:
        return self.monitor_source_alert_repeat_minutes

    @property
    def tweet_retention_days(self) -> int:
        return self.monitor_tweet_retention_days

    @property
    def hit_retention_days(self) -> int:
        return self.monitor_hit_retention_days

    @property
    def notify_lang(self) -> str:
        return self.monitor_notify_lang

    @property
    def service(self) -> ServiceConfig:
        return ServiceConfig(host=self.monitor_host, port=self.monitor_port)

    @property
    def sources(self) -> SourcesConfig:
        return SourcesConfig(
            twitterapi_io=TwitterapiIoConfig(
                api_key=self.twitterapi_io_key, include_replies=self.monitor_include_replies
            ),
            rsshub=RsshubConfig(
                base_url=self.rsshub_base_url,
                route=self.rsshub_route,
                access_key=self.rsshub_access_key,
                include_replies=self.monitor_include_replies,
            ),
        )

    @property
    def notifiers(self) -> NotifiersConfig:
        return NotifiersConfig(
            feishu=FeishuConfig(webhook=self.feishu_webhook),
            dingtalk=DingtalkConfig(webhook=self.dingtalk_webhook),
            wecom=WecomConfig(webhook=self.wecom_webhook),
            bark=BarkConfig(server_url=self.bark_url),
            telegram=TelegramConfig(bot_token=self.tg_bot_token, chat_id=self.tg_chat_id),
        )

    @property
    def ai(self) -> AiConfig:
        """AI 配置视图：按 MONITOR_AI_PROVIDER 选出对应厂商的 Key（各厂商 Key 可同时留存，切换不丢）。"""
        provider = (self.monitor_ai_provider or "deepseek").strip().lower()
        keys = {
            "deepseek": self.deepseek_api_key,
            "openai": self.openai_api_key,
            "anthropic": self.anthropic_api_key,
            "glm": self.glm_api_key,
        }
        return AiConfig(
            provider=provider,
            api_key=keys.get(provider, ""),
            model=self.monitor_ai_model,
            base_url=self.monitor_ai_base_url,
            review=self.monitor_ai_review,
            timeout=self.monitor_ai_timeout,
        )

    @cached_property
    def matcher(self) -> MatcherConfig:
        """命中规则：含 JSON 解析与校验，结果按实例缓存（避免每请求重复解析）。"""
        raw = self.monitor_rules_json
        if not raw:
            return MatcherConfig()
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, list) or not parsed:
                raise ValueError("必须是非空数组")
            return MatcherConfig(rules=[RuleConfig(**r) for r in parsed])
        except (ValueError, TypeError) as e:
            log.warning("MONITOR_RULES_JSON 解析失败（%s），使用内置默认规则", e)
            return MatcherConfig()


def load_config() -> Settings:
    """加载配置：OS 环境变量 > .env（ROOT 下）> 内置默认值。"""
    return Settings()
