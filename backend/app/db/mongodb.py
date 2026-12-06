import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
import certifi
import motor.motor_asyncio
from pymongo import ASCENDING
from pymongo.errors import (
    AutoReconnect,
    ConnectionFailure,
    DuplicateKeyError,
    ExecutionTimeout,
    NetworkTimeout,
    PyMongoError,
    ServerSelectionTimeoutError,
)
from app.core.config import settings

logger = logging.getLogger("forma.db")


def _is_connection_or_tls_error(exc: Exception) -> bool:
    if isinstance(exc, DuplicateKeyError):
        return False
    if isinstance(
        exc,
        (
            AutoReconnect,
            ConnectionFailure,
            ServerSelectionTimeoutError,
            NetworkTimeout,
            ExecutionTimeout,
        ),
    ):
        return True
    if isinstance(exc, PyMongoError):
        msg = str(exc).lower()
        return any(tok in msg for tok in ("ssl", "tls", "handshake", "socket", "timeout", "timed out", "connection"))
    return False


class InMemoryAsyncCursor:
    """Async cursor mimicking Motor's AsyncIOMotorCursor."""

    def __init__(self, docs: List[Dict[str, Any]]):
        self._docs = list(docs)
        self._index = 0

    @staticmethod
    def _sort_comparable(val: Any) -> tuple:
        if val is None or val == "":
            return (0, 0.0, "")
        if isinstance(val, datetime):
            dt = val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
            return (1, dt.timestamp(), "")
        if isinstance(val, (int, float)):
            return (1, float(val), "")
        s = str(val)
        try:
            parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
            dt = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
            return (1, dt.timestamp(), s)
        except Exception:
            return (2, 0.0, s)

    def sort(self, key_or_list: Any, direction: int = 1):
        if isinstance(key_or_list, str):
            reverse = direction == -1
            self._docs.sort(key=lambda d: self._sort_comparable(d.get(key_or_list)), reverse=reverse)
        elif isinstance(key_or_list, list) and len(key_or_list) > 0:
            k, d = key_or_list[0]
            reverse = d == -1
            self._docs.sort(key=lambda item: self._sort_comparable(item.get(k)), reverse=reverse)
        return self

    def limit(self, n: int):
        self._docs = self._docs[:n]
        return self

    def skip(self, n: int):
        self._docs = self._docs[n:]
        return self

    async def to_list(self, length: Optional[int] = None) -> List[Dict[str, Any]]:
        docs = [dict(d) for d in self._docs]
        if length is not None:
            return docs[:length]
        return docs

    def __aiter__(self):
        self._index = 0
        return self

    async def __anext__(self):
        if self._index < len(self._docs):
            doc = dict(self._docs[self._index])
            self._index += 1
            return doc
        raise StopAsyncIteration


class InMemoryAsyncCollection:
    """
    In-memory async mock collection to guarantee complete functionality
    even when an external MongoDB daemon or Atlas instance is not yet connected.
    Matches Motor's AsyncIOMotorCollection interface for find_one, insert_one, update_one, delete_one, etc.
    """

    def __init__(self, name: str):
        self.name = name
        self._docs: List[Dict[str, Any]] = []
        self._unique_fields: List[str] = []

    async def create_index(self, keys: Any, unique: bool = False, **kwargs):
        if unique:
            if isinstance(keys, str):
                self._unique_fields.append(keys)
            elif isinstance(keys, list) and len(keys) > 0:
                self._unique_fields.append(keys[0][0])
        return f"{self.name}_idx"

    def _matches(self, doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
        for k, v in query.items():
            if k == "$or" and isinstance(v, list):
                if not any(self._matches(doc, q) for q in v):
                    return False
                continue
            if k not in doc:
                return False
            doc_val = doc[k]
            if isinstance(v, dict):
                # Handle operators like $gt, $lt, $in
                if "$gt" in v and not (doc_val > v["$gt"]):
                    return False
                if "$lt" in v and not (doc_val < v["$lt"]):
                    return False
                if "$in" in v and doc_val not in v["$in"]:
                    return False
            elif doc_val != v:
                return False
        return True

    def find(self, query: Optional[Dict[str, Any]] = None) -> InMemoryAsyncCursor:
        q = query or {}
        now = datetime.now(timezone.utc)
        self._docs = [
            d for d in self._docs 
            if not ("expires_at" in d and isinstance(d["expires_at"], datetime) and d["expires_at"] < now)
        ]
        matched = [dict(d) for d in self._docs if self._matches(d, q)]
        return InMemoryAsyncCursor(matched)

    async def find_one(self, query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        # Auto-purge expired docs if expires_at in doc
        now = datetime.now(timezone.utc)
        self._docs = [
            d for d in self._docs 
            if not ("expires_at" in d and isinstance(d["expires_at"], datetime) and d["expires_at"] < now)
        ]
        for doc in self._docs:
            if self._matches(doc, query):
                return dict(doc)
        return None

    async def insert_one(self, doc: Dict[str, Any]):
        for field in self._unique_fields:
            if field in doc:
                for existing in self._docs:
                    if existing.get(field) == doc[field]:
                        raise DuplicateKeyError(f"E11000 duplicate key error collection: {self.name} index: {field}_1")
        item = dict(doc)
        if "_id" not in item:
            item["_id"] = str(len(self._docs) + 1)
        self._docs.append(item)
        class InsertResult:
            inserted_id = item["_id"]
        return InsertResult()

    async def update_one(self, query: Dict[str, Any], update: Dict[str, Any], upsert: bool = False):
        class UpdateResult:
            matched_count = 0
            modified_count = 0
            upserted_id = None

        res = UpdateResult()
        for doc in self._docs:
            if self._matches(doc, query):
                res.matched_count += 1
                if "$set" in update:
                    for k, v in update["$set"].items():
                        doc[k] = v
                    res.modified_count += 1
                break
        if res.matched_count == 0 and upsert:
            new_doc: Dict[str, Any] = {}
            for k, v in query.items():
                if not k.startswith("$") and not isinstance(v, dict):
                    new_doc[k] = v
            if "$set" in update and isinstance(update["$set"], dict):
                new_doc.update(update["$set"])
            inserted = await self.insert_one(new_doc)
            res.upserted_id = inserted.inserted_id
        return res

    async def delete_one(self, query: Dict[str, Any]):
        class DeleteResult:
            deleted_count = 0

        res = DeleteResult()
        for i, doc in enumerate(self._docs):
            if self._matches(doc, query):
                del self._docs[i]
                res.deleted_count = 1
                break
        return res

    async def delete_many(self, query: Dict[str, Any]):
        class DeleteResult:
            deleted_count = 0

        res = DeleteResult()
        initial_len = len(self._docs)
        self._docs = [d for d in self._docs if not self._matches(d, query)]
        res.deleted_count = initial_len - len(self._docs)
        return res


class ResilientCursor:
    """Wraps a Motor cursor and transparently fails over to InMemoryAsyncCollection on network/TLS drops."""

    def __init__(self, manager: "MongoDBManager", name: str, query: Optional[Dict[str, Any]], primary_cursor: Any, fallback_coll: InMemoryAsyncCollection):
        self._manager = manager
        self._name = name
        self._query = query
        self._primary_cursor = primary_cursor
        self._fallback_coll = fallback_coll
        self._ops: List[tuple] = []
        self._active_cursor: Any = None

    def sort(self, key_or_list: Any, direction: int = 1):
        self._ops.append(("sort", (key_or_list, direction)))
        if self._primary_cursor is not None:
            self._primary_cursor = self._primary_cursor.sort(key_or_list, direction)
        return self

    def limit(self, n: int):
        self._ops.append(("limit", (n,)))
        if self._primary_cursor is not None:
            self._primary_cursor = self._primary_cursor.limit(n)
        return self

    def skip(self, n: int):
        self._ops.append(("skip", (n,)))
        if self._primary_cursor is not None:
            self._primary_cursor = self._primary_cursor.skip(n)
        return self

    def _build_fallback_cursor(self) -> InMemoryAsyncCursor:
        cursor = self._fallback_coll.find(self._query)
        for op, args in self._ops:
            cursor = getattr(cursor, op)(*args)
        return cursor

    async def to_list(self, length: Optional[int] = None) -> List[Dict[str, Any]]:
        if self._manager._use_fallback or self._primary_cursor is None:
            return await self._build_fallback_cursor().to_list(length)
        try:
            return await self._primary_cursor.to_list(length)
        except Exception as exc:
            if _is_connection_or_tls_error(exc):
                self._manager._activate_fallback(f"{self._name}.find.to_list", exc)
                return await self._build_fallback_cursor().to_list(length)
            raise

    def __aiter__(self):
        if self._manager._use_fallback or self._primary_cursor is None:
            self._active_cursor = self._build_fallback_cursor().__aiter__()
        else:
            self._active_cursor = self._primary_cursor.__aiter__()
        return self

    async def __anext__(self):
        try:
            return await self._active_cursor.__anext__()
        except StopAsyncIteration:
            raise
        except Exception as exc:
            if _is_connection_or_tls_error(exc):
                self._manager._activate_fallback(f"{self._name}.find.__anext__", exc)
                self._active_cursor = self._build_fallback_cursor().__aiter__()
                return await self._active_cursor.__anext__()
            raise


class ResilientMongoCollection:
    """
    Proxies Motor collection calls with live-session in-memory shadowing and
    automatic failover when MongoDB Atlas throws TLS/AutoReconnect errors mid-flight.
    """

    def __init__(self, manager: "MongoDBManager", name: str, primary: Any, fallback: InMemoryAsyncCollection):
        self._manager = manager
        self._name = name
        self._primary = primary
        self._fallback = fallback

    async def create_index(self, keys: Any, unique: bool = False, **kwargs):
        await self._fallback.create_index(keys, unique=unique, **kwargs)
        if self._manager._use_fallback or self._primary is None:
            return f"{self._name}_idx"
        try:
            return await self._primary.create_index(keys, unique=unique, **kwargs)
        except Exception as exc:
            if _is_connection_or_tls_error(exc):
                self._manager._activate_fallback(f"{self._name}.create_index", exc)
                return f"{self._name}_idx"
            raise

    def find(self, query: Optional[Dict[str, Any]] = None) -> ResilientCursor:
        primary_cursor = None if (self._manager._use_fallback or self._primary is None) else self._primary.find(query or {})
        return ResilientCursor(self._manager, self._name, query, primary_cursor, self._fallback)

    async def find_one(self, query: Dict[str, Any], *args, **kwargs) -> Optional[Dict[str, Any]]:
        if self._manager._use_fallback or self._primary is None:
            return await self._fallback.find_one(query)
        try:
            doc = await self._primary.find_one(query, *args, **kwargs)
            if doc is None:
                return await self._fallback.find_one(query)
            return doc
        except Exception as exc:
            if _is_connection_or_tls_error(exc):
                self._manager._activate_fallback(f"{self._name}.find_one", exc)
                return await self._fallback.find_one(query)
            raise

    async def insert_one(self, doc: Dict[str, Any], *args, **kwargs):
        if self._manager._use_fallback or self._primary is None:
            return await self._fallback.insert_one(doc)
        try:
            res = await self._primary.insert_one(doc, *args, **kwargs)
            try:
                await self._fallback.insert_one(dict(doc))
            except Exception:
                pass
            return res
        except Exception as exc:
            if _is_connection_or_tls_error(exc):
                self._manager._activate_fallback(f"{self._name}.insert_one", exc)
                return await self._fallback.insert_one(doc)
            raise

    async def update_one(self, query: Dict[str, Any], update: Dict[str, Any], upsert: bool = False, *args, **kwargs):
        if self._manager._use_fallback or self._primary is None:
            return await self._fallback.update_one(query, update, upsert=upsert)
        try:
            res = await self._primary.update_one(query, update, upsert=upsert, *args, **kwargs)
            try:
                await self._fallback.update_one(query, update, upsert=True)
            except Exception:
                pass
            return res
        except Exception as exc:
            if _is_connection_or_tls_error(exc):
                self._manager._activate_fallback(f"{self._name}.update_one", exc)
                return await self._fallback.update_one(query, update, upsert=True)
            raise

    async def delete_one(self, query: Dict[str, Any], *args, **kwargs):
        if self._manager._use_fallback or self._primary is None:
            return await self._fallback.delete_one(query)
        try:
            res = await self._primary.delete_one(query, *args, **kwargs)
            try:
                await self._fallback.delete_one(query)
            except Exception:
                pass
            return res
        except Exception as exc:
            if _is_connection_or_tls_error(exc):
                self._manager._activate_fallback(f"{self._name}.delete_one", exc)
                return await self._fallback.delete_one(query)
            raise

    async def delete_many(self, query: Dict[str, Any], *args, **kwargs):
        if self._manager._use_fallback or self._primary is None:
            return await self._fallback.delete_many(query)
        try:
            res = await self._primary.delete_many(query, *args, **kwargs)
            try:
                await self._fallback.delete_many(query)
            except Exception:
                pass
            return res
        except Exception as exc:
            if _is_connection_or_tls_error(exc):
                self._manager._activate_fallback(f"{self._name}.delete_many", exc)
                return await self._fallback.delete_many(query)
            raise


class MongoDBManager:
    def __init__(self):
        self.client: Optional[motor.motor_asyncio.AsyncIOMotorClient] = None
        self.db: Any = None
        self.is_connected: bool = False
        self._use_fallback: bool = False
        self._mock_collections: Dict[str, InMemoryAsyncCollection] = {}

    def _get_mock_collection(self, name: str) -> InMemoryAsyncCollection:
        if name not in self._mock_collections:
            self._mock_collections[name] = InMemoryAsyncCollection(name)
        return self._mock_collections[name]

    def _activate_fallback(self, operation: str, exc: Exception):
        if not self._use_fallback:
            logger.warning(
                "MongoDB connection/TLS error during %s (%s). Falling back to resilient in-memory store for this session.",
                operation,
                exc,
            )
        self.is_connected = False
        self._use_fallback = True

    def get_collection(self, name: str):
        fallback = self._get_mock_collection(name)
        if self._use_fallback or not self.is_connected or self.db is None:
            return fallback
        return ResilientMongoCollection(self, name, self.db[name], fallback)

    @property
    def users(self):
        return self.get_collection("users")

    @property
    def sessions(self):
        return self.get_collection("sessions")

    @property
    def password_resets(self):
        return self.get_collection("password_resets")

    @property
    def email_verifications(self):
        return self.get_collection("email_verifications")

    @property
    def projects(self):
        return self.get_collection("projects")

    @property
    def project_versions(self):
        return self.get_collection("project_versions")

    @property
    def generations(self):
        return self.get_collection("generations")

    @property
    def conversations(self):
        return self.get_collection("conversations")

    async def connect(self):
        """Initializes connection to MongoDB Atlas / server with explicit TLS & resilient fallback."""
        uri = (settings.MONGODB_URI or "").strip()
        uri_lower = uri.lower()
        is_placeholder = (
            not uri
            or "<username>" in uri_lower
            or "<password>" in uri_lower
            or "<cluster>" in uri_lower
        )
        is_remote_or_srv = (
            "mongodb+srv://" in uri_lower
            or ("localhost" not in uri_lower and "127.0.0.1" not in uri_lower)
        )
        is_tls = "mongodb+srv://" in uri_lower or "tls=true" in uri_lower or "ssl=true" in uri_lower

        server_sel_ms = (
            int(getattr(settings, "MONGODB_SERVER_SELECTION_TIMEOUT_MS", 15000) or 15000)
            if is_remote_or_srv
            else 3000
        )
        connect_ms = (
            int(getattr(settings, "MONGODB_CONNECT_TIMEOUT_MS", 10000) or 10000)
            if is_remote_or_srv
            else 3000
        )
        # Ensure serverSelectionTimeoutMS >= connectTimeoutMS so initial Atlas SRV + 3-shard TLS handshake never times out early
        server_sel_ms = max(server_sel_ms, connect_ms)

        try:
            if is_placeholder:
                raise ValueError("MONGODB_URI is empty or contains placeholder tokens")

            client_kwargs: Dict[str, Any] = {
                "serverSelectionTimeoutMS": server_sel_ms,
                "connectTimeoutMS": connect_ms,
                "socketTimeoutMS": 20000,
                "maxIdleTimeMS": 45000,
                "retryWrites": True,
                "retryReads": True,
            }
            if is_tls:
                client_kwargs["tls"] = True
                client_kwargs["tlsCAFile"] = certifi.where()

            max_attempts = 2 if is_remote_or_srv else 1
            last_exc: Optional[Exception] = None
            for attempt in range(max_attempts):
                try:
                    self.client = motor.motor_asyncio.AsyncIOMotorClient(uri, **client_kwargs)
                    await self.client.admin.command("ping")
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    if self.client is not None:
                        try:
                            self.client.close()
                        except Exception:
                            pass
                        self.client = None
                    if attempt + 1 < max_attempts and _is_connection_or_tls_error(exc):
                        await asyncio.sleep(1.0)
                        continue
                    raise
            if last_exc is not None:
                raise last_exc

            self.db = self.client[settings.MONGODB_DATABASE]
            self.is_connected = True
            self._use_fallback = False
            logger.info("Connected to MongoDB successfully at %s", settings.MONGODB_DATABASE)
            await self.init_indexes()
            await self.seed_demo_user()
        except Exception as exc:
            atlas_hint = ""
            if is_remote_or_srv and _is_connection_or_tls_error(exc):
                atlas_hint = " (If deploying on Render/cloud, verify Atlas Network Access allows 0.0.0.0/0 and cluster is not paused.)"
            logger.warning(
                "Could not connect to live MongoDB. Using resilient memory-backed store for sessions/users: %s%s",
                exc,
                atlas_hint,
            )
            self.is_connected = False
            self._use_fallback = True
            await self.init_indexes()
            await self.seed_demo_user()

    async def seed_demo_user(self):
        """Ensures the demo user exists for seamless evaluation and login testing."""
        try:
            demo_email = "alex@forma.dev"
            existing = await self.users.find_one({"email": demo_email})
            if not existing:
                from app.core.security import hash_password
                now = datetime.now(timezone.utc)
                await self.users.insert_one({
                    "name": "Alex River",
                    "email": demo_email,
                    "password_hash": hash_password("FormaSecure2026!"),
                    "email_verified": True,
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                })
                logger.info("Demo account alex@forma.dev provisioned.")
        except Exception as e:
            logger.warning("Notice on demo user seeding: %s", e)

    async def init_indexes(self):
        """Ensures indexes for users, sessions, and verification tokens."""
        try:
            # Users: unique index on normalized email
            await self.users.create_index("email", unique=True)

            # Sessions: unique index on hashed session token, TTL on expires_at
            await self.sessions.create_index("session_id_hash", unique=True)
            await self.sessions.create_index("expires_at", expireAfterSeconds=0)
            await self.sessions.create_index("user_id")

            # Password Resets: unique on token_hash, TTL on expires_at
            await self.password_resets.create_index("token_hash", unique=True)
            await self.password_resets.create_index("expires_at", expireAfterSeconds=0)
            await self.password_resets.create_index("user_id")

            # Email Verifications: unique on token_hash, TTL on expires_at
            await self.email_verifications.create_index("token_hash", unique=True)
            await self.email_verifications.create_index("expires_at", expireAfterSeconds=0)

            # Projects: user_id index and updated_at
            await self.projects.create_index("id", unique=True)
            await self.projects.create_index("user_id")
            await self.projects.create_index("updated_at")

            # Project Versions: project_id and version_number
            await self.project_versions.create_index([("project_id", ASCENDING), ("version_number", ASCENDING)])

            # Generations: generation_id index
            await self.generations.create_index("generation_id", unique=True)
            await self.generations.create_index("user_id")

            # Conversations: project_id index
            await self.conversations.create_index("project_id")
        except Exception as e:
            logger.warning("Index initialization notice: %s", e)

    async def close(self):
        if self.client:
            self.client.close()
            self.is_connected = False


db_manager = MongoDBManager()
