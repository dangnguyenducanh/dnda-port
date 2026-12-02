"""dnda-port API: CV chat search, game leaderboard and contact messages on PostgreSQL.

Runs as a Vercel Python function (vercel.json rewrites /api/* here) or locally:
    DATABASE_URL=postgresql://... uvicorn api.index:app --port 18451
The schema and the knowledge base are created/synced on the first request of each
process, so a fresh database needs no manual migration.
"""
import hashlib
import os
import re
import threading

import psycopg
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

app = FastAPI(title="dnda-port API", docs_url="/api/docs", openapi_url="/api/openapi.json")

# --- knowledge base: what the chat bot can answer (from the CV, profile and pinned repos) ---
# (topic, extra search keywords, answer). Keywords widen full-text matching; answers are shown verbatim.
KB = [
    ("greeting", "hi hello hey yo who are you bot",
     "Hi! I'm Duc Anh's bot ♟. I answer from his CV, so ask about his work, research, projects, stack, or how to reach him."),
    ("about", "about yourself introduce background summary tell me who is duc anh harry wilson",
     "Dang Nguyen Duc Anh (Harry Wilson to friends abroad) is an AI Engineer in Hanoi. He grew up playing chess, "
     "found programming through the same curiosity, and now builds multi-agent LLM systems, retrieval platforms and Text2SQL agents."),
    ("work", "work job current role company employer ript research institute posts telecommunications what do you do engineer",
     "Since March 2025 he's an AI Engineer at the Research Institute of Posts and Telecommunications (RIPT) in Hanoi, "
     "building the multi-agent chatbot and retrieval platform behind 110+ production bots."),
    ("chatbot-platform", "chatbot platform multi agent multiagent dag directed acyclic graph pipeline parallel nodes langgraph qdrant fastapi production bots",
     "At RIPT he architected and built the enterprise multi-agent chatbot and retrieval platform on FastAPI, LangGraph and Qdrant: "
     "a directed acyclic graph (DAG) pipeline with parallel execution nodes, powering 110+ production bots."),
    ("latency", "latency performance speed optimize optimization fast slow timeout timeouts seconds retrieval search node",
     "At RIPT he diagnosed slow search logic and set up automated per-node timeouts, cutting that node's average latency by about 9 seconds."),
    ("distillation", "distillation distill fine tuning finetune finetuning open weights local model cost api llm cloud policy on premise",
     "He distilled conversational agent policies from cloud LLMs into a local open-weights model via full fine-tuning on 110k+ chat messages, "
     "keeping data on-premise and cutting cloud LLM API costs."),
    ("research", "research researcher university luxembourg ui2code ui code html css javascript agents advisor van hoang le benchmark clip",
     "Since August 2026 he's an undergraduate researcher (AI agents) with the University of Luxembourg, advised by Postdoc Van-Hoang Le. "
     "He investigates UI-to-code generation (HTML/CSS/JavaScript) with multi-step AI agents, extending a published benchmark and codebase, "
     "and experiments on the refinement loop (drafting, visual feedback, polishing) and stopping policies. Tools: Python, PyTorch, CLIP score, LangGraph."),
    ("fit-exchange", "fukuoka fit japan exchange student program energy simulation collaborative full stack text2sql chatbot saving",
     "From December 2025 to March 2026 he was a full-stack developer in a student exchange between the Fukuoka Institute of Technology (FIT) and PTIT, "
     "on a collaborative energy simulation. He built a Text2SQL chatbot that recommends energy-saving behaviour from household energy statistics, "
     "using PostgreSQL/TimescaleDB and FastAPI."),
    ("education", "education university degree study student school ptit graduate graduation major minor bachelor",
     "He's studying for a B.S. in Information Technology at PTIT (Posts and Telecommunications Institute of Technology) in Hanoi, "
     "expected to graduate in April 2029. Majors: AI, data science, ML and DL; minors: software engineering and maths."),
    ("projects", "projects portfolio built build github pinned side work showcase",
     "Pinned projects: a vector search engine with HNSW written from scratch, Mars terrain segmentation on NASA's AI4MARS, bone age estimation "
     "from hand X-rays, a YouTube summarizer on Qwen3-0.6B, The Healthy Lab (a full-stack restaurant site), and a personal finance app with Zalo "
     "and Telegram bots. Ask about any of them!"),
    ("vector-search", "vector search engine hnsw embeddings ann nearest neighbor neighbour from scratch numpy numba faiss hnswlib recall int8 delete filter",
     "Vector Search Engine: exact search plus an HNSW index written from scratch (no FAISS/hnswlib), with Numba-compiled loops and a lock-free parallel build. "
     "0.982 recall@10 at 0.15 ms/query on 120k AG News embeddings, 57× faster than exact search, and recall within 0.009 of hnswlib and FAISS. "
     "It repairs the graph on delete (7–19× faster than rebuilding), plans filtered searches by cost (recall ≥ 0.99) and stores int8 vectors (4× less memory)."),
    ("mars-terrain", "mars rover terrain segmentation nasa jpl ai4mars curiosity navcam deeplabv3 deeplab sand bedrock rock soil iou computer vision",
     "Mars Terrain Segmentation: DeepLabV3+ (ResNet-50) labels every pixel of a Curiosity navcam image as soil, bedrock, sand or big rock, the terrain map "
     "a rover needs to drive safely, on NASA JPL's AI4MARS. 0.825 mIoU on the strictest expert-labelled test set (all-soil baseline 0.128) and sand IoU 0.974; "
     "big rock is only 0.04% of pixels, so false alarms hold its IoU to 0.40 even though 96.6% of it is found."),
    ("bone-age", "bone age estimation hand x ray xray radiograph pediatric children growth rsna resnet medical imaging regression mae",
     "Bone Age from Hand X-Rays: a ResNet-50 reads a child's left-hand X-ray plus the child's sex and predicts bone age in months, which pediatricians "
     "compare with real age to spot growth disorders. On 1,262 held-out children from RSNA Pediatric Bone Age the error is 6.69 months MAE "
     "(boys 6.55, girls 6.85), 79% lower than the per-sex baseline, with a bias of +0.6 months."),
    ("ytb", "youtube summarizer summary summarize video transcript whisper qwen captions notes",
     "The YouTube summarizer turns a link into structured notes (overview, key points, takeaway) with Qwen3-0.6B, using captions or local faster-whisper. "
     "He's fine-tuning it and measuring faithfulness on a golden set of 50 transcripts (in progress)."),
    ("healthy-lab", "healthy lab restaurant website web nextjs next ordering order bowl booking table full stack supabase",
     "The Healthy Lab is a full-stack restaurant site for his Web Programming class: ordering, a live-priced bowl builder, table booking and staff dashboards, "
     "built with Next.js 16 + FastAPI on Vercel and Postgres on Supabase with row-level security."),
    ("finance-bots", "finance money expense expenses spending budget wallet personal zalo telegram bot bots chat receipt mongodb langgraph rrf fusion routing assistant kie",
     "His Zalo-Telegram finance app is a multi-agent AI chatbot in LangGraph, deployed as Telegram and Zalo bots, that helps users plan spending and answers "
     "their financial questions. Skill and tool calls are routed by fusing keyword matching and bge-m3 embeddings with Reciprocal Rank Fusion: hit@1 98.2% "
     "on 55 eval questions, vs 94.5% for keywords and 72.7% for embeddings alone. Its receipt pipeline (OpenCV, PaddleOCR, spatial KIE) raised KIE F1 from "
     "52.4% to 78.9% and total-amount F1 from 20.0% to 85.2% over raw OCR + regex. Live at sochitieu-btl.vercel.app."),
    ("stack", "skills stack tools languages technologies tech frameworks libraries python sql pytorch mongodb",
     "Languages: Python, SQL. Frameworks and libraries: PyTorch, OpenCV, PaddleOCR, LangGraph, LangChain, FastAPI. "
     "Databases and tools: PostgreSQL, pgvector, Qdrant, MongoDB, Git, GitHub, Hugging Face, Kaggle."),
    ("rag", "rag retrieval augmented generation search vector database pgvector qdrant bm25 hybrid",
     "Retrieval is his daily work: Qdrant-backed retrieval for 110+ production bots at RIPT, keyword + bge-m3 routing fused with RRF in his finance app, "
     "and an HNSW index written from scratch."),
    ("spoken-languages", "speak spoken english vietnamese ielts language languages",
     "Vietnamese (native) and English (IELTS 6.0)."),
    ("chess", "chess hobby hobbies free time fun play player",
     "He grew up as a chess player: evenings over a board, calculating lines and learning to lose gracefully. "
     "He stopped playing seriously, but says he's still playing chess; now the pieces are agents."),
    ("contact", "contact email mail reach message talk linkedin connect text",
     "Email ducanhdn.ptit@gmail.com, LinkedIn linkedin.com/in/dangnguyenducanh, or use the text_me button at the bottom of this page."),
    ("hiring", "hire hiring available availability internship intern job jobs opportunity opportunities open role roles collaborate collaboration",
     "He's open to AI Engineer (LLM) roles and research collaborations. Email ducanhdn.ptit@gmail.com."),
    ("location", "where location based live city country hanoi vietnam timezone",
     "Hanoi, Vietnam."),
    ("site", "site website this page built how made stack frontend backend database chat bot work",
     "This site: a TypeScript + Vite frontend and a FastAPI + PostgreSQL backend. This chat is Postgres full-text search over facts from his CV, no LLM involved."),
    ("game", "game play pawn climb leaderboard score",
     "Pawn climb: hop the pawn up the board with ← → (or A/D), grab ♛ for +5, and reach rank 8 to promote. Scores go on a shared leaderboard."),
]

FALLBACK = ("I only know what's on Duc Anh's CV, and that one's not in it. Try asking about his work, research, "
            "projects or stack, or email him at ducanhdn.ptit@gmail.com.")

SCHEMA = """
create table if not exists kb (
  topic    text primary key,
  keywords text not null,
  answer   text not null,
  tsv tsvector generated always as (
    setweight(to_tsvector('english', topic || ' ' || keywords), 'A') ||
    setweight(to_tsvector('english', answer), 'B')) stored
);
create index if not exists kb_tsv on kb using gin (tsv);
create table if not exists scores (
  id bigserial primary key,
  name text not null check (char_length(name) between 1 and 16),
  score integer not null check (score between 0 and 100000),
  ip_hash text not null,
  created_at timestamptz not null default now()
);
create index if not exists scores_top on scores (score desc, created_at);
create table if not exists messages (
  id bigserial primary key,
  name text not null check (char_length(name) between 1 and 80),
  contact text not null default '' check (char_length(contact) <= 120),
  body text not null check (char_length(body) between 1 and 2000),
  ip_hash text not null,
  created_at timestamptz not null default now()
);
"""

_ready = False
_lock = threading.Lock()


def connect():
    url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    if not url:
        raise HTTPException(503, "database not configured")
    conn = psycopg.connect(url, autocommit=True, connect_timeout=5)
    global _ready
    if not _ready:
        with _lock:
            if not _ready:
                conn.execute(SCHEMA)
                with conn.cursor() as cur:  # keep the KB in sync with this file
                    cur.executemany(
                        "insert into kb (topic, keywords, answer) values (%s, %s, %s) "
                        "on conflict (topic) do update set keywords = excluded.keywords, answer = excluded.answer",
                        KB)
                    cur.execute("delete from kb where topic <> all(%s)", ([t for t, _, _ in KB],))
                _ready = True
    return conn


def ip_hash(request: Request) -> str:
    ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")).split(",")[0].strip()
    return hashlib.sha256(f"{os.environ.get('IP_SALT', 'dnda-port')}:{ip}".encode()).hexdigest()[:16]


def throttle(conn, table: str, who: str, limit: int, minutes: int = 10):
    # table is one of our two literal names, never user input
    n = conn.execute(f"select count(*) from {table} where ip_hash = %s and created_at > now() - make_interval(mins => %s)",
                     (who, minutes)).fetchone()[0]
    if n >= limit:
        raise HTTPException(429, "slow down a little")


# --- routes ----------------------------------------------------------------------------------------
class ChatIn(BaseModel):
    q: str = Field(min_length=1, max_length=300)


class ChatOut(BaseModel):
    answer: str
    topic: str | None
    matched: bool


class ScoreIn(BaseModel):
    name: str = Field(min_length=1, max_length=16)
    score: int = Field(ge=0, le=100000)

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        v = v.strip()
        if not re.fullmatch(r"[\w .\-]{1,16}", v):
            raise ValueError("letters, digits, space, . _ - only")
        return v


class Score(BaseModel):
    name: str
    score: int


class MessageIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    contact: str = Field(default="", max_length=120)
    body: str = Field(min_length=1, max_length=2000)
    website: str = ""  # honeypot: humans never see this field


@app.get("/api/health")
def health():
    with connect() as conn:
        conn.execute("select 1")
    return {"ok": True}


@app.post("/api/chat", response_model=ChatOut)
def chat(inp: ChatIn):
    words = re.findall(r"[a-z0-9]+", inp.q.lower())[:24]  # alnum only: safe to join into a tsquery
    if not words:
        return ChatOut(answer=FALLBACK, topic=None, matched=False)
    with connect() as conn:
        row = conn.execute(
            "select topic, answer from kb, to_tsquery('english', %s) query "
            "where tsv @@ query order by ts_rank_cd(tsv, query, 32) desc, topic limit 1",
            (" | ".join(words),)).fetchone()
    if row is None:
        return ChatOut(answer=FALLBACK, topic=None, matched=False)
    return ChatOut(answer=row[1], topic=row[0], matched=True)


@app.get("/api/scores", response_model=list[Score])
def top_scores():
    with connect() as conn:
        rows = conn.execute("select name, score from scores order by score desc, created_at limit 10").fetchall()
    return [Score(name=n, score=s) for n, s in rows]


@app.post("/api/scores", response_model=list[Score], status_code=201)
def add_score(inp: ScoreIn, request: Request):
    who = ip_hash(request)
    with connect() as conn:
        throttle(conn, "scores", who, limit=20)
        conn.execute("insert into scores (name, score, ip_hash) values (%s, %s, %s)", (inp.name, inp.score, who))
    return top_scores()


@app.post("/api/messages", status_code=201)
def add_message(inp: MessageIn, request: Request):
    if inp.website:  # bot filled the hidden field: pretend success, store nothing
        return {"ok": True}
    who = ip_hash(request)
    with connect() as conn:
        throttle(conn, "messages", who, limit=3)
        conn.execute("insert into messages (name, contact, body, ip_hash) values (%s, %s, %s, %s)",
                     (inp.name.strip(), inp.contact.strip(), inp.body.strip(), who))
    return {"ok": True}
