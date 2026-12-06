"""Generate the synthetic course catalog in data/synthetic/ (deterministic).

    python scripts/gen_synthetic_catalog.py

Why synthetic. The hackathon catalog has 12 real courses from one vendor. With
12 items nearly any retriever puts the right course in the top 5, so an
evaluation cannot tell a cross-encoder from plain fusion, and a portfolio repo
should not ship a third party's branded content. This generator produces about
150 courses across the nine schema categories.

How retrieval is kept honest. Each course is described in three registers:
  * the TITLE uses the technical name ("Vector Databases: Indexing and ANN Search"),
  * OBJECTIVES use the learner's words ("find the most similar items in millions
    of records in milliseconds"),
  * the OVERVIEW uses a third phrasing.
So a paraphrased query does not lexically hit the title, and a reranker that
reads query and course together has something real to win on.

Every record validates against data/course.schema.json and carries
`"synthetic": true` in a `_comment_synthetic` note. Same seed, same output.
"""
from __future__ import annotations

import json
import pathlib
import random
import re

OUT = pathlib.Path("data/synthetic")
SEED = 42

# category -> list of cores: (subject, technical title stem, learner intent,
#                             skills, project, role)
CORES: dict[str, list[tuple[str, str, str, list[str], str, str]]] = {
    "Agentic AI": [
        ("tool-calling agents", "Tool-Calling Agents with LangGraph",
         "build assistants that decide which API to call and recover when a call fails",
         ["LangGraph", "function calling", "ReAct", "tool schemas", "state machines", "retries"],
         "Travel-booking agent that calls flight and hotel APIs", "Agentic AI Engineer"),
        ("multi-agent systems", "Multi-Agent Orchestration Patterns",
         "split a complex job across several cooperating AI workers with a supervisor",
         ["supervisor pattern", "CrewAI", "AutoGen", "message passing", "handoffs", "LangGraph"],
         "Research team of agents that writes a cited market report", "AI Systems Architect"),
        ("agent memory", "Long-Term Memory for AI Agents",
         "make an assistant remember users across sessions without leaking private facts",
         ["episodic memory", "vector stores", "summarization", "checkpointers", "Redis", "PII redaction"],
         "Personal tutor that remembers each learner's weak topics", "Agentic AI Engineer"),
        ("agent evaluation", "Evaluating and Red-Teaming Agents",
         "measure whether an autonomous assistant actually finishes tasks safely",
         ["trajectory evaluation", "LLM-as-judge", "golden datasets", "Langfuse", "red teaming", "pass@k"],
         "Regression suite that gates an agent release in CI", "AI Quality Engineer"),
        ("human-in-the-loop", "Human-in-the-Loop Agent Workflows",
         "pause an automated process so a person can approve risky actions",
         ["interrupts", "approval queues", "LangGraph", "audit logs", "state persistence", "RBAC"],
         "Refund agent that escalates large refunds to a manager", "Agentic AI Engineer"),
        ("browser agents", "Computer-Use and Browser Automation Agents",
         "let an AI operate websites and desktop apps the way a person would",
         ["Playwright", "DOM grounding", "screenshots", "action spaces", "sandboxing", "guardrails"],
         "Agent that fills government forms from a PDF", "Automation Engineer"),
        ("MCP", "Model Context Protocol Servers",
         "connect AI assistants to company tools through one standard interface",
         ["Model Context Protocol", "JSON-RPC", "OAuth", "tool discovery", "FastAPI", "resource templates"],
         "MCP server exposing a ticketing system to assistants", "AI Platform Engineer"),
        ("planning", "Planning and Reasoning Agents",
         "get AI to break a big goal into ordered steps and re-plan when something changes",
         ["plan-and-execute", "tree of thoughts", "reflection", "task decomposition", "LangGraph", "budgets"],
         "Project-planning agent that schedules a product launch", "Agentic AI Engineer"),
    ],
    "GenAI / LLM Engineering": [
        ("RAG", "Retrieval-Augmented Generation from Scratch",
         "answer questions from your own documents without the model making things up",
         ["chunking", "embeddings", "vector search", "hybrid search", "re-ranking", "citations"],
         "Policy-handbook assistant that cites the paragraph it used", "LLM Engineer"),
        ("prompt engineering", "Prompt Engineering and Structured Outputs",
         "get consistent, machine-readable answers out of a language model",
         ["few-shot prompting", "JSON schema", "Pydantic", "chain-of-thought", "prompt versioning", "evaluation"],
         "Invoice extractor that returns validated JSON", "LLM Engineer"),
        ("fine-tuning", "Fine-Tuning LLMs with LoRA and QLoRA",
         "teach an open model your company's tone and domain vocabulary cheaply",
         ["LoRA", "QLoRA", "PEFT", "Hugging Face Transformers", "instruction datasets", "quantization"],
         "Support-ticket classifier tuned on 5k labelled tickets", "ML Engineer"),
        ("LLM APIs", "Production LLM APIs and Gateways",
         "call several model providers reliably with fallbacks and cost control",
         ["OpenAI-compatible APIs", "streaming", "rate limits", "circuit breakers", "caching", "token budgets"],
         "Gateway that fails over between three model providers", "AI Platform Engineer"),
        ("semantic search", "Semantic Search and Embedding Models",
         "find documents by meaning instead of exact keywords",
         ["sentence embeddings", "cosine similarity", "bi-encoders", "cross-encoders", "pgvector", "evaluation"],
         "Search engine for a support knowledge base", "Search Engineer"),
        ("GenAI apps", "Full-Stack Generative AI Applications",
         "ship a chat product with login, history and streaming answers",
         ["FastAPI", "React", "server-sent events", "auth", "Postgres", "LangChain"],
         "Multi-user chat app with conversation history", "Full-Stack AI Developer"),
        ("LLM security", "Securing LLM Applications",
         "stop users from tricking your chatbot into leaking data or misbehaving",
         ["prompt injection", "jailbreaks", "output filtering", "PII redaction", "OWASP LLM Top 10", "guardrails"],
         "Guardrail layer that blocks injection attempts", "AI Security Engineer"),
        ("multimodal", "Multimodal Models for Text, Images and Audio",
         "build apps that understand photos, screenshots and voice notes together",
         ["vision-language models", "CLIP", "Whisper", "image captioning", "multimodal RAG", "OCR"],
         "Receipt reader that answers questions about expenses", "Multimodal AI Engineer"),
    ],
    "Data Science": [
        ("statistics", "Applied Statistics for Data Science",
         "decide whether a difference in numbers is real or just noise",
         ["hypothesis testing", "confidence intervals", "p-values", "bootstrapping", "regression", "SciPy"],
         "Analysis of a pricing experiment's revenue impact", "Data Scientist"),
        ("machine learning", "Machine Learning with scikit-learn",
         "predict outcomes like churn or price from historical tables",
         ["scikit-learn", "feature engineering", "cross-validation", "gradient boosting", "pipelines", "metrics"],
         "Customer-churn predictor with explainable features", "Data Scientist"),
        ("deep learning", "Deep Learning with PyTorch",
         "train neural networks that learn patterns humans cannot write as rules",
         ["PyTorch", "backpropagation", "CNNs", "optimizers", "regularization", "GPU training"],
         "Image classifier trained on a custom dataset", "Deep Learning Engineer"),
        ("time series", "Time Series Forecasting",
         "predict next month's demand from past sales with seasonality",
         ["ARIMA", "Prophet", "seasonality", "lag features", "backtesting", "LightGBM"],
         "Weekly demand forecast for a retail chain", "Forecasting Analyst"),
        ("experimentation", "A/B Testing and Causal Inference",
         "prove that a product change caused the improvement you are seeing",
         ["A/B testing", "power analysis", "difference-in-differences", "propensity scores", "CUPED", "uplift"],
         "Experiment design for a checkout redesign", "Product Data Scientist"),
        ("recommenders", "Recommender Systems",
         "suggest the next product or article each user is most likely to want",
         ["collaborative filtering", "matrix factorization", "implicit feedback", "two-tower models", "ranking metrics", "cold start"],
         "Course recommender evaluated with nDCG", "ML Engineer"),
        ("Python for DS", "Python for Data Analysis",
         "clean, reshape and summarise messy spreadsheets with code",
         ["pandas", "NumPy", "Jupyter", "data cleaning", "groupby", "matplotlib"],
         "Cleaning pipeline for a public health dataset", "Data Analyst"),
        ("explainability", "Interpretable and Fair Machine Learning",
         "explain why a model made a decision and check it treats groups fairly",
         ["SHAP", "LIME", "fairness metrics", "bias audits", "model cards", "partial dependence"],
         "Fairness audit of a credit-scoring model", "Responsible AI Specialist"),
    ],
    "Data Engineering": [
        ("ETL", "ETL Pipelines with Python and SQL",
         "move data from many sources into one reliable place every night",
         ["ETL", "SQL", "incremental loads", "idempotency", "data validation", "Python"],
         "Nightly pipeline from three SaaS APIs into a warehouse", "Data Engineer"),
        ("Spark", "Big Data Processing with Apache Spark",
         "crunch billions of rows that do not fit on one machine",
         ["Apache Spark", "PySpark", "partitioning", "shuffles", "DataFrames", "Delta Lake"],
         "Clickstream aggregation over a year of logs", "Big Data Engineer"),
        ("streaming", "Real-Time Streaming with Kafka",
         "react to events the moment they happen instead of waiting for a batch",
         ["Apache Kafka", "consumer groups", "exactly-once", "Flink", "schema registry", "windowing"],
         "Fraud alerting on a live payments stream", "Streaming Engineer"),
        ("orchestration", "Workflow Orchestration with Airflow",
         "schedule dependent data jobs and retry the ones that fail",
         ["Apache Airflow", "DAGs", "sensors", "backfills", "Dagster", "alerting"],
         "Orchestrated pipeline with SLAs and retries", "Data Engineer"),
        ("warehousing", "Modern Data Warehousing with dbt",
         "turn raw tables into trusted, documented models analysts can use",
         ["dbt", "dimensional modelling", "Snowflake", "BigQuery", "tests", "lineage"],
         "Star schema for an e-commerce analytics team", "Analytics Engineer"),
        ("data quality", "Data Quality and Observability",
         "catch broken or missing data before it reaches a dashboard",
         ["Great Expectations", "data contracts", "freshness checks", "anomaly detection", "lineage", "SLAs"],
         "Data contract checks on a revenue pipeline", "Data Reliability Engineer"),
        ("lakehouse", "Lakehouse Architecture with Delta and Iceberg",
         "store cheap files but query them like a database",
         ["Delta Lake", "Apache Iceberg", "Parquet", "time travel", "compaction", "object storage"],
         "Lakehouse migration of a legacy warehouse", "Data Platform Engineer"),
        ("SQL", "Advanced SQL for Engineers",
         "write fast queries that answer hard questions in one pass",
         ["window functions", "CTEs", "query plans", "indexing", "PostgreSQL", "partitioning"],
         "Cohort-retention query tuned from minutes to seconds", "Data Engineer"),
    ],
    "MLOps / LLMOps": [
        ("model serving", "Model Serving and Inference APIs",
         "put a trained model behind an API that stays fast under load",
         ["FastAPI", "ONNX Runtime", "batching", "autoscaling", "latency budgets", "Docker"],
         "Low-latency inference service with load tests", "MLOps Engineer"),
        ("CI/CD for ML", "CI/CD for Machine Learning",
         "release new model versions automatically without breaking production",
         ["GitHub Actions", "model registry", "canary releases", "quality gates", "DVC", "reproducibility"],
         "Pipeline that blocks a model whose accuracy regresses", "MLOps Engineer"),
        ("experiment tracking", "Experiment Tracking with MLflow",
         "keep track of which data, code and settings produced each model",
         ["MLflow", "Weights & Biases", "artifacts", "hyperparameter search", "lineage", "model registry"],
         "Tracked hyperparameter sweep with a promoted champion", "ML Engineer"),
        ("monitoring", "Monitoring Models in Production",
         "notice when a deployed model quietly gets worse",
         ["data drift", "concept drift", "Prometheus", "Grafana", "alerting", "shadow deployments"],
         "Drift dashboard with alert thresholds", "ML Reliability Engineer"),
        ("LLM observability", "LLM Observability with OpenTelemetry and Langfuse",
         "see every prompt, token and dollar your AI features spend",
         ["OpenTelemetry", "Langfuse", "tracing", "cost tracking", "prompt versions", "evaluation scores"],
         "Traced RAG app with per-user cost reports", "LLMOps Engineer"),
        ("feature stores", "Feature Stores and Training Data Pipelines",
         "serve the exact same inputs to training and to live predictions",
         ["Feast", "point-in-time joins", "online stores", "offline stores", "Redis", "backfills"],
         "Feature store backing a real-time recommender", "ML Platform Engineer"),
        ("Kubernetes for ML", "Kubernetes for Machine Learning Workloads",
         "run training jobs and model servers on a shared cluster",
         ["Kubernetes", "Helm", "KServe", "GPU scheduling", "autoscaling", "Kubeflow"],
         "Multi-model serving cluster with autoscaling", "ML Platform Engineer"),
        ("LLM evaluation", "Evaluating LLM Applications",
         "know whether a prompt or model change made answers better or worse",
         ["golden datasets", "RAGAS", "LLM-as-judge", "nDCG", "regression tests", "human review"],
         "Evaluation harness that gates prompt changes", "AI Quality Engineer"),
    ],
    "NLP": [
        ("text classification", "Text Classification with Transformers",
         "sort incoming messages into topics or urgency levels automatically",
         ["BERT", "tokenization", "fine-tuning", "class imbalance", "Hugging Face", "F1 score"],
         "Email triage model for a support desk", "NLP Engineer"),
        ("NER", "Named Entity Recognition and Information Extraction",
         "pull names, dates and amounts out of contracts and reports",
         ["spaCy", "NER", "relation extraction", "regular expressions", "annotation", "CRF"],
         "Contract parser that extracts parties and deadlines", "NLP Engineer"),
        ("sentiment", "Sentiment and Opinion Mining",
         "find out how customers feel about each part of a product from reviews",
         ["aspect-based sentiment", "transformers", "lexicons", "topic modelling", "dashboards", "sarcasm handling"],
         "Review analytics for a hotel chain", "NLP Analyst"),
        ("summarization", "Text Summarization",
         "condense long meetings and documents into the few points that matter",
         ["abstractive summarization", "extractive summarization", "ROUGE", "map-reduce", "long context", "faithfulness"],
         "Meeting-notes summarizer with action items", "NLP Engineer"),
        ("translation", "Machine Translation and Multilingual NLP",
         "serve users in many languages from one model",
         ["machine translation", "multilingual embeddings", "BLEU", "transliteration", "low-resource languages", "MarianMT"],
         "Support bot answering in Hindi, Tamil and English", "NLP Engineer"),
        ("speech", "Speech Recognition and Voice Interfaces",
         "turn phone calls and voice commands into searchable text",
         ["Whisper", "ASR", "diarization", "voice activity detection", "text-to-speech", "streaming audio"],
         "Call-centre transcription with speaker labels", "Speech Engineer"),
        ("text search", "Classical Information Retrieval",
         "rank documents for a query the way search engines did before neural nets",
         ["BM25", "TF-IDF", "inverted indexes", "query expansion", "Elasticsearch", "evaluation"],
         "Keyword search engine benchmarked against BM25", "Search Engineer"),
        ("NLP foundations", "Natural Language Processing Foundations",
         "understand how computers turn sentences into numbers they can reason about",
         ["tokenization", "word embeddings", "word2vec", "RNNs", "attention", "language models"],
         "Next-word predictor trained from scratch", "NLP Engineer"),
    ],
    "Computer Vision": [
        ("image classification", "Image Classification with CNNs",
         "teach a model to tell what is in a photo",
         ["convolutional networks", "ResNet", "transfer learning", "data augmentation", "PyTorch", "accuracy metrics"],
         "Plant-disease detector from leaf photos", "Computer Vision Engineer"),
        ("object detection", "Object Detection with YOLO",
         "find and box every person, car or product in an image or video",
         ["YOLO", "bounding boxes", "anchor-free detection", "mAP", "non-max suppression", "labelling"],
         "Shelf-stock detector for a supermarket", "Computer Vision Engineer"),
        ("segmentation", "Image Segmentation",
         "outline exactly which pixels belong to each object",
         ["U-Net", "Mask R-CNN", "Segment Anything", "IoU", "medical imaging", "annotation"],
         "Tumour segmentation on MRI slices", "Medical Imaging Engineer"),
        ("OCR", "Document AI and OCR",
         "read text and tables from scanned forms and invoices",
         ["OCR", "Tesseract", "layout analysis", "table extraction", "LayoutLM", "PDF parsing"],
         "Invoice digitizer that outputs structured fields", "Document AI Engineer"),
        ("video analytics", "Video Analytics and Tracking",
         "follow objects across frames and count events in live camera feeds",
         ["object tracking", "DeepSORT", "optical flow", "OpenCV", "edge inference", "streams"],
         "Footfall counter for a retail store", "Video Analytics Engineer"),
        ("generative vision", "Diffusion Models and Image Generation",
         "create and edit images from a text description",
         ["Stable Diffusion", "diffusion", "ControlNet", "LoRA", "inpainting", "prompting"],
         "Product-photo generator with brand styles", "Generative AI Engineer"),
        ("edge vision", "Computer Vision on Edge Devices",
         "run vision models on phones and cameras without the cloud",
         ["TensorRT", "quantization", "ONNX", "Jetson", "pruning", "latency"],
         "On-device defect detector for a factory line", "Edge AI Engineer"),
        ("OpenCV", "Classical Computer Vision with OpenCV",
         "measure, filter and transform images with proven algorithms",
         ["OpenCV", "edge detection", "feature matching", "homography", "camera calibration", "morphology"],
         "Document scanner that straightens photos", "Computer Vision Engineer"),
    ],
    "Analytics": [
        ("BI dashboards", "Business Intelligence with Power BI",
         "build dashboards managers actually open every Monday",
         ["Power BI", "DAX", "data modelling", "KPIs", "drill-through", "row-level security"],
         "Sales performance dashboard with regional drill-down", "BI Analyst"),
        ("Tableau", "Data Visualization with Tableau",
         "turn tables into charts that make the point in seconds",
         ["Tableau", "calculated fields", "LOD expressions", "dashboards", "storytelling", "colour"],
         "Interactive story on city air quality", "Data Visualization Analyst"),
        ("Excel", "Excel for Business Analysis",
         "answer business questions fast with spreadsheets",
         ["Excel", "pivot tables", "XLOOKUP", "Power Query", "what-if analysis", "charts"],
         "Budget model with scenario switches", "Business Analyst"),
        ("product analytics", "Product Analytics",
         "learn which features keep users coming back",
         ["funnels", "retention cohorts", "event tracking", "Mixpanel", "North Star metric", "segmentation"],
         "Activation funnel analysis for a SaaS app", "Product Analyst"),
        ("marketing analytics", "Marketing Analytics and Attribution",
         "work out which campaigns actually bring in paying customers",
         ["attribution models", "marketing mix modelling", "CAC", "LTV", "Google Analytics", "SQL"],
         "Channel attribution report with budget advice", "Marketing Analyst"),
        ("analytics SQL", "SQL for Data Analysts",
         "get answers from a company database without waiting for engineering",
         ["SQL", "joins", "aggregations", "window functions", "CTEs", "data dictionaries"],
         "Revenue report built from raw order tables", "Data Analyst"),
        ("storytelling", "Data Storytelling for Decision Makers",
         "present findings so leaders understand them and act",
         ["narrative structure", "chart selection", "executive summaries", "slide design", "uncertainty", "recommendations"],
         "Board-ready memo from a churn analysis", "Analytics Consultant"),
        ("financial analytics", "Financial Analytics and Forecasting",
         "model revenue, costs and cash so the business can plan",
         ["financial modelling", "unit economics", "variance analysis", "forecasting", "Python", "Excel"],
         "Three-statement model for a subscription startup", "Financial Analyst"),
    ],
    "Cloud": [
        ("AWS fundamentals", "AWS Cloud Fundamentals",
         "host applications on rented servers and pay only for what you use",
         ["EC2", "S3", "IAM", "VPC", "RDS", "cost management"],
         "Three-tier web app deployed on AWS", "Cloud Engineer"),
        ("serverless", "Serverless Applications",
         "run code without managing any servers at all",
         ["AWS Lambda", "API Gateway", "DynamoDB", "event-driven design", "cold starts", "Step Functions"],
         "Image-thumbnail service triggered by uploads", "Cloud Developer"),
        ("containers", "Docker and Containerized Deployments",
         "package an app so it runs the same on every machine",
         ["Docker", "multi-stage builds", "docker compose", "registries", "health checks", "image security"],
         "Compose stack for an API, database and cache", "DevOps Engineer"),
        ("Kubernetes", "Kubernetes in Production",
         "keep many services running, scaled and healed automatically",
         ["Kubernetes", "deployments", "services", "ingress", "Helm", "autoscaling"],
         "Microservices cluster with rolling updates", "Platform Engineer"),
        ("IaC", "Infrastructure as Code with Terraform",
         "create cloud resources from version-controlled files instead of clicking",
         ["Terraform", "modules", "state management", "plan and apply", "drift detection", "GitOps"],
         "Reusable Terraform modules for a VPC and database", "DevOps Engineer"),
        ("GCP", "Google Cloud for Data and AI",
         "run analytics and AI workloads on Google's managed services",
         ["BigQuery", "Vertex AI", "Cloud Run", "Pub/Sub", "IAM", "Dataflow"],
         "Analytics pipeline from Pub/Sub to BigQuery", "Cloud Data Engineer"),
        ("Azure", "Microsoft Azure for AI Workloads",
         "build AI features on Microsoft's cloud with enterprise controls",
         ["Azure OpenAI", "Azure Functions", "Cosmos DB", "Entra ID", "AI Search", "Key Vault"],
         "Internal Q&A bot on Azure with SSO", "Azure AI Engineer"),
        ("cloud security", "Cloud Security and Identity",
         "lock down cloud accounts so a leaked key does not become a breach",
         ["least privilege", "IAM policies", "secrets management", "encryption", "audit logging", "zero trust"],
         "Security baseline for a new AWS account", "Cloud Security Engineer"),
    ],
}

LEVEL_ANGLES = {
    "beginner": ["Foundations", "for Beginners", "Essentials"],
    "intermediate": ["in Practice", "Hands-On", "Applied Projects"],
    "advanced": ["Advanced Patterns", "at Scale", "Deep Dive"],
}
OVERVIEW_TEMPLATES = [
    "A {level} course for people who want to {intent}. It covers {s0}, {s1} and {s2}, "
    "and ends with a guided project: {project}. Suited to anyone heading towards a {role} role.",
    "This {mode} program shows how to {intent}. You work through {s0} and {s1}, then apply "
    "{s2} and {s3} in a capstone: {project}. The pace assumes {prior}.",
    "Learn to {intent}, step by step. The material moves from {s0} to {s3}, with "
    "exercises on {s1} and {s2} along the way, and finishes with {project_lc}.",
]
PRIOR = {
    "beginner": "no prior experience beyond basic computer skills",
    "intermediate": "comfortable Python and some prior exposure to the topic",
    "advanced": "production experience with the fundamentals",
}
INSTRUCTORS = ["A. Rao", "M. Fernandes", "S. Iyer", "J. Okafor", "L. Chen", "P. Nair",
               "R. Gupta", "T. Müller", "K. Sato", "D. Mensah", "E. Kowalski", "N. Haddad"]


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def price_for(rng: random.Random, band: str) -> int:
    lo, hi = {"low": (499, 2999), "mid": (3000, 9999), "high": (10000, 24999)}[band]
    return rng.randrange(lo, hi + 1, 100) if hi - lo >= 100 else lo


def course(rng, category, core, level, others):
    subject, title_stem, intent, skills, project, role = core
    angle = rng.choice(LEVEL_ANGLES[level])
    title = f"{title_stem}: {angle}" if not angle.startswith(("for", "in", "at")) \
        else f"{title_stem} {angle}"
    slug = slugify(title)
    mode = rng.choice(["self-paced", "self-paced", "recorded"])
    picked = rng.sample(skills, k=len(skills))
    band = rng.choice(["low", "mid", "mid", "high"]) if level != "beginner" \
        else rng.choice(["low", "low", "mid"])
    is_free = level == "beginner" and rng.random() < 0.12
    s = picked + [subject]
    overview = rng.choice(OVERVIEW_TEMPLATES).format(
        level=level, intent=intent, s0=s[0], s1=s[1], s2=s[2], s3=s[3], project=project,
        project_lc=project[0].lower() + project[1:], role=role, mode=mode, prior=PRIOR[level])
    objectives = [
        f"Be able to {intent}, choosing between {s[0]} and {s[1]} for the job at hand",
        f"Apply {s[2]} and {s[3]} to a realistic problem and explain the trade-offs",
        f"Ship a working project — {project.lower()} — and evaluate it honestly",
    ]
    groups = [
        {"group": f"Core ideas of {subject}", "modules": [f"What {s[0]} solves", f"Working with {s[1]}"]},
        {"group": "Building it hands-on", "modules": [f"{s[2]} in practice", f"{s[3]} step by step"]},
        {"group": "Capstone and review", "modules": [project, "Evaluation and next steps"]},
    ]
    rec = {
        "slug": slug,
        "title": title,
        "_comment_synthetic": "SYNTHETIC course generated by scripts/gen_synthetic_catalog.py "
                              "for retrieval evaluation. Not a real product.",
        "overview": overview,
        "category": category,
        "secondary_categories": rng.sample(others, k=rng.randint(0, 2)),
        "level": level,
        "price": 0 if is_free else price_for(rng, band),
        "currency": "INR",
        "price_band": "free" if is_free else band,
        "is_free": is_free,
        "rating": round(rng.uniform(3.8, 4.9), 1),
        "source_platform": "other",
        "format": {"mode": mode,
                   "content_updated": f"2026-{rng.randint(1, 10):02d}-{rng.randint(1, 28):02d}"},
        "objectives": objectives,
        "module_groups": groups,
        "projects": [project],
        "skills": picked,
        "career_roles": [role],
        "mentors": [rng.choice(INSTRUCTORS)],
        "prereq_ids": [],
        "related_ids": [],
        "source_url": f"https://example.com/courses/{slug}",
        "is_active": True,
    }
    return rec


def build() -> list[dict]:
    rng = random.Random(SEED)
    cats = list(CORES)
    out: list[dict] = []
    for category, cores in CORES.items():
        others = [c for c in cats if c != category]
        for i, core in enumerate(cores):
            # Two levels per core; the first two cores of each category get a third.
            levels = ["beginner", "intermediate", "advanced"]
            rng.shuffle(levels)
            n = 3 if i < 2 else 2
            for level in sorted(levels[:n], key=["beginner", "intermediate", "advanced"].index):
                out.append(course(rng, category, core, level, others))
    # Ladder edges inside each (category, core): beginner -> intermediate -> advanced.
    by_stem: dict[str, list[dict]] = {}
    for r in out:
        by_stem.setdefault(r["title"].split(":")[0].split(" for ")[0], []).append(r)
    order = {"beginner": 0, "intermediate": 1, "advanced": 2}
    for group in by_stem.values():
        group.sort(key=lambda r: order[r["level"]])
        for a, b in zip(group, group[1:]):
            b["prereq_ids"].append(a["slug"])
            a["related_ids"].append(b["slug"])
    # Unique slugs are an invariant, not a hope.
    slugs = [r["slug"] for r in out]
    assert len(slugs) == len(set(slugs)), "duplicate slug"
    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.json"):
        old.unlink()
    courses = build()
    for r in courses:
        # newline="\n": byte-identical output on Windows and Linux.
        with open(OUT / f"{r['slug']}.json", "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(r, ensure_ascii=False, indent=2) + "\n")
    print(f"wrote {len(courses)} courses to {OUT}/")


if __name__ == "__main__":
    main()
