"""按应用配置组装问答服务、仓库和模型客户端。"""

import logging
from urllib.parse import urlsplit

from .clients.http import HTTPChatModel, HTTPEmbeddingModel
from .clients.web import DeepSeekWebSearch, PublicPageReader
from .core.config import Settings
from .db.snapshot import runtime_dataset
from .repository.demo import DemoRepository
from .repository.mysql import MySQLRepository
from .repository.neo4j import Neo4jRepository
from .service.answer import AnswerBuilder
from .service.chat import QAService
from .service.understand import QueryUnderstander
from .service.web_evidence import WebEvidenceLookup

logger = logging.getLogger(__name__)


def build_service(settings: Settings | None = None) -> QAService:
    settings = settings or Settings.from_env()
    dataset = runtime_dataset(settings)
    if settings.backend == "demo":
        facts = knowledge = DemoRepository(dataset, settings)
    else:
        facts = MySQLRepository(settings, dataset)
        knowledge = Neo4jRepository(settings, dataset)
    chat = HTTPChatModel(settings) if settings.llm_model else None
    embedding = HTTPEmbeddingModel(settings) if settings.embedding_model else None
    web_lookup = None
    if settings.enable_web_fallback:
        chat_url = urlsplit(settings.llm_base_url)
        search_key = settings.llm_api_key.get_secret_value()
        if chat_url.scheme == "https" and chat_url.netloc.lower() in {"api.deepseek.com", "api.deepseek.com:443"} and search_key:
            web_lookup = WebEvidenceLookup(DeepSeekWebSearch(search_key), PublicPageReader())
        else:
            logger.warning("网页兜底需要官方 DeepSeek 地址 https://api.deepseek.com 和 LLM_API_KEY。")
    if settings.enable_db_fallback and (settings.backend != "database" or chat is None):
        logger.warning("数据库规划兜底需要 database 模式和已配置的聊天模型。")
    return QAService(facts, knowledge, settings, QueryUnderstander(chat), AnswerBuilder(chat), embedding, web_lookup=web_lookup)
