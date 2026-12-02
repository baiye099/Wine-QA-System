"""显式离线演示适配器；仅用正式清洗记录，不伪造数据库或语义召回。"""

from copy import deepcopy
from collections import Counter

from ..core.config import Settings
from ..core.errors import KnowledgeNotReady
from ..models.dataset import Dataset
from ..models.product_rules import TYPE_FIELDS, attach_prices, matches_filters
from ..schemas.query import EntityRef, ProductFilters
from ..schemas.response import KnowledgeChunk, ProductFlavor, Source


class DemoRepository:
    def __init__(self, dataset: Dataset, settings: Settings):
        self.dataset, self.settings = dataset, settings
        self.catalog = {r["entity_id"]: r for r in dataset.catalog}
        self.product_map = {r["product_id"]: r for r in dataset.tables["products"]}
        self.winery_map = {r["winery_id"]: r for r in dataset.tables["wineries"]}
        self.source_map = {r["source_id"]: r for r in dataset.tables["sources"]}

    def ensure_ready(self) -> None:
        pass

    def aliases(self) -> list[dict]:
        return [{"alias": r["alias"], "entity_id": r["entity_id"], "entity_type": r["entity_type"],
                 "name": self.catalog[r["entity_id"]]["name"]} for r in self.dataset.tables["aliases"]]

    def entities(self, entity_ids: list[str]) -> list[EntityRef]:
        return [EntityRef(**{k: self.catalog[e][k] for k in ("entity_id", "entity_type", "name")}) for e in dict.fromkeys(entity_ids) if e in self.catalog]

    def products(self, product_ids: list[str]) -> list[dict]:
        rows = []
        for pid in dict.fromkeys(product_ids):
            if pid not in self.product_map:
                continue
            row = deepcopy(self.product_map[pid])
            row["winery_name"] = self.winery_map[row["winery_id"]]["name"]
            row["region_name"] = self.catalog.get(row.get("region_id"), {}).get("name")
            rows.append(row)
        return attach_prices(rows, self.dataset.tables["price_observations"], self.settings)

    def wineries(self, winery_ids: list[str]) -> list[dict]:
        return [deepcopy(self.winery_map[w]) for w in dict.fromkeys(winery_ids) if w in self.winery_map]

    def list_wineries(self, limit: int | None, region_id: str | None = None,
                      *, after_winery_id: str | None = None) -> list[dict]:
        rows = [row for winery_id, row in sorted(self.winery_map.items())
                if (region_id is None or row.get("region_id") == region_id)
                and (after_winery_id is None or winery_id > after_winery_id)]
        return [{"winery_id": row["winery_id"], "name": row["name"], "region_id": row.get("region_id"),
                 "region_name": self.catalog.get(row.get("region_id"), {}).get("name"),
                 "source_ids": list(row["source_ids"])} for row in rows[:limit]]

    def summarize_product_types(self, filters: ProductFilters) -> list[dict]:
        if filters.price_min is not None or filters.price_max is not None:
            raise ValueError("类型汇总不支持价格条件")
        rows = self.filter_products(filters, None, None)
        result = []
        for field in TYPE_FIELDS:
            values = (row.get(field) if row.get("field_filter_eligibility", {}).get(field) else None for row in rows)
            counts = Counter(str(int(value)) if isinstance(value, bool) else value for value in values)
            result.extend({"dimension": field, "value": value, "count": count}
                          for value, count in sorted(counts.items(), key=lambda pair: pair[0] or ""))
        return result

    def filter_products(self, filters: ProductFilters, product_ids: list[str] | None, limit: int | None,
                        *, after_product_id: str | None = None) -> list[dict]:
        ids = sorted(self.product_map if product_ids is None else product_ids)
        if after_product_id is not None:
            ids = [product_id for product_id in ids if product_id > after_product_id]
        return [p for p in self.products(ids) if matches_filters(p, filters)][:limit]

    def sources(self, source_ids: list[str]) -> list[Source]:
        keys = ("source_id", "title", "url", "publisher", "evidence_form")
        return [Source(**{k: self.source_map[s].get(k) for k in keys}) for s in dict.fromkeys(source_ids) if s in self.source_map]

    def related(self, entity_ids: list[str], limit: int = 3) -> list[KnowledgeChunk]:
        return [KnowledgeChunk.from_record(r) for r in self.dataset.tables["knowledge"]
                if r["retrieval_allowed"] and set(entity_ids).intersection(r["entity_ids"])][:limit]

    def product_flavors(self, product_ids: list[str]) -> list[ProductFlavor]:
        if not product_ids:
            return []
        targets = set(product_ids)
        flavors = [
            ProductFlavor(product_id=row["head_id"], flavor_id=row["tail_id"],
                          label=self.catalog[row["tail_id"]]["name"], source_ids=row["source_ids"])
            for row in self.dataset.tables["relations"]
            if row["relation_type"] == "HAS_FLAVOR" and row["head_id"] in targets and row["review_status"] == "accepted"
        ]
        return sorted(flavors, key=lambda flavor: (flavor.product_id, flavor.flavor_id))

    def ensure_vector_ready(self) -> None:
        raise KnowledgeNotReady("离线演示未连接 Neo4j 向量索引，知识语义问答尚未就绪。")

    def search(self, vector: list[float], entity_ids: list[str], category: str | None, limit: int) -> list[KnowledgeChunk]:
        self.ensure_vector_ready()
        return []

    def close(self) -> None:
        pass

