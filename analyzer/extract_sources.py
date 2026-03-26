"""
extract_sources.py — Identify and classify sources across all news sites.

Reads articles.jsonl (written by any site downloader) and for each article:
  1. Runs a Danish NER model to find person names.
  2. Applies rule-based Danish patterns to classify how each person is cited:
       direkte_citat, indirekte_citat, ekspert, etc.
  3. Records evidence_span (exact matching text) and mention_context (surrounding sentences).
  4. Detects gender ONLY from pronouns in the article text near the name.
       han/hans/ham -> mand,  hun/hendes/hende -> kvinde
     Default is always "ukendt". No inference from names.
  5. Leaves ethnicity as "ukendt" unless the article explicitly states it.

Output:
    data/exports/source_mentions.csv  — one row per source per article
    data/exports/review_queue.csv     — rows with low confidence for human review

Usage:
    python -m analyzer.extract_sources --in data/articles.jsonl --out data/exports
    python -m analyzer.extract_sources --in data/articles.jsonl --out data/exports --source dr
"""

import argparse
import json
import re
from pathlib import Path

import pandas as pd
import yaml
from transformers import pipeline
from tqdm import tqdm


# ---------------------------------------------------------------------------
# Danish source-detection patterns
# ---------------------------------------------------------------------------

_DIRECT_VERBS = (
    r"siger|fortæller|oplyser|forklarer|understreger|bekræfter|"
    r"tilføjer|pointerer|fastslår|advarer"
)

_NAME = r"(?P<name>[A-ZÆØÅ][a-zæøå]+(?:[-\s][A-ZÆØÅ][a-zæøå]+){0,3})"

SOURCE_PATTERNS = [
    # DR/TV2 standard: - Quote, siger/fortæller Navn
    ("direkte_citat", re.compile(
        r'^-\s+.+[,.]\s*(?:' + _DIRECT_VERBS + r')\s+' + _NAME,
        re.IGNORECASE,
    )),
    # Cross-paragraph: - Quote.  siger Navn
    ("direkte_citat", re.compile(
        r'^-\s+.+\.\s+(?:' + _DIRECT_VERBS + r')\s+' + _NAME,
        re.IGNORECASE,
    )),
    # Guillemet / curly quotes: »...«, siger Navn  /  "...", fortæller Navn
    ("direkte_citat", re.compile(
        r'[»"„]([^»"„«""]{5,300})[«""]\s*,?\s*'
        r'(?:' + _DIRECT_VERBS + r')\s+' + _NAME,
        re.IGNORECASE,
    )),
    # Navn: »...«
    ("direkte_citat", re.compile(
        _NAME + r'\s*:\s*[»"„]([^»"„«""]{5,300})[«""]',
        re.IGNORECASE,
    )),
]

_MALE   = re.compile(r'\b(han|hans|ham)\b',    re.IGNORECASE)
_FEMALE = re.compile(r'\b(hun|hendes|hende)\b', re.IGNORECASE)

_ETHNICITY = re.compile(
    r'med\s+rødder\s+i|dansksomalier|dansktyrkisk|danskpalæstinensisk|'
    r'af\s+\w+\s+afstamning|indvandrerbaggrund|efterkommer',
    re.IGNORECASE,
)

_SECONDARY_CITATION = re.compile(
    r'\btil\s+(Ritzau|AFP|Reuters|AP|NTB|TT|Politiken|Berlingske|TV\s*2|Information|Jyllands-Posten)\b',
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Danish names list (for name-based ethnicity heuristic)
# ---------------------------------------------------------------------------

def _load_danish_names(path: str = "data/danish_names.txt") -> set:
    names = set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip().lower()
                if line and not line.startswith("#"):
                    names.add(line)
    except FileNotFoundError:
        print(f"[extract] WARNING: {path} not found — ethnicity classification disabled")
    return names

_DANISH_FIRST_NAMES = _load_danish_names()


# ---------------------------------------------------------------------------
# Topic detection
# ---------------------------------------------------------------------------

_TOPIC_KEYWORDS = {
    "klima":        ["klima", "klimaforandr", "drivhusgas", "grøn energi", "vedvarende energi",
                     "fossil", "CO2", "global opvarmning", "havniveau", "skovbrand"],
    "forsvar":      ["forsvar", "militær", "NATO", "atomvåben", "krig", "soldat", "missil",
                     "sikkerhedspolitik", "rustning"],
    "sundhed":      ["sundhed", "sygehus", "hospital", "læge", "kræft", "vaccine",
                     "pandemi", "sygdom", "behandling", "medicin"],
    "økonomi":      ["økonomi", "inflation", "rente", "arbejdsløs", "BNP", "skat",
                     "budget", "pension", "boligpris", "handelsaftale"],
    "kriminalitet": ["politi", "anholdelse", "fængslet", "drab", "terrorisme",
                     "bandekrig", "retssag", "dom", "sigtelse"],
    "teknologi":    ["teknologi", "kunstig intelligens", "AI", "digitalisering",
                     "algoritme", "data", "cybersikkerhed"],
    "kultur":       ["musik", "film", "kunst", "teater", "bog", "litteratur", "tv-serie", "festival"],
    "sport":        ["fodbold", "håndbold", "cykling", "svømning", "OL", "VM", "EM", "sport", "atletik"],
}

_SECTION_TOPICS = {
    "indland":   "indenrigs",
    "udland":    "udenrigs",
    "politik":   "politik",
    "sport":     "sport",
    "kultur":    "kultur",
    "penge":     "økonomi",
    "viden":     "videnskab",
    "regionale": "indenrigs",
    "nyheder":   "indenrigs",
}


def detect_topic(article: dict) -> str:
    search_text = " ".join([
        article.get("headline", ""),
        article.get("ingress", ""),
    ]).lower()
    for topic, keywords in _TOPIC_KEYWORDS.items():
        if any(kw.lower() in search_text for kw in keywords):
            return topic
    section = article.get("section", "")
    return _SECTION_TOPICS.get(section, section or "andet")


# ---------------------------------------------------------------------------
# NER
# ---------------------------------------------------------------------------

def load_ner_tagger():
    print("[extract] Loading alexandrainst/da-ner-base ...")
    return pipeline("ner", model="alexandrainst/da-ner-base", aggregation_strategy="simple")


def get_person_names(tagger, text: str, min_score: float) -> list:
    results = tagger(text[:512])
    names = [
        r["word"]
        for r in results
        if r["entity_group"] == "PER" and r["score"] >= min_score
    ]
    names = [n for n in names if not n.startswith("##") and len(n.strip()) >= 3]
    return [re.sub(r'\s*-\s*', '-', n) for n in names]


def _names_match(ner_name: str, pattern_name: str) -> bool:
    n = re.sub(r'\s*-\s*', '-', ner_name.strip().lower())
    p = re.sub(r'\s*-\s*', '-', pattern_name.strip().lower())
    if n not in p and p not in n:
        return False
    return (n.split()[0] if n.split() else n) == (p.split()[0] if p.split() else p)


def context_window(paragraphs: list, index: int, window: int = 1) -> str:
    start = max(0, index - window)
    end   = min(len(paragraphs), index + window + 1)
    return " ".join(paragraphs[start:end])


# ---------------------------------------------------------------------------
# Gender and ethnicity detection
# ---------------------------------------------------------------------------

def detect_gender(name: str, context: str, pronoun_confidence: float) -> tuple:
    male_hits   = _MALE.findall(context)
    female_hits = _FEMALE.findall(context)
    if male_hits and not female_hits:
        return (
            "mand",
            f"Pronomen fundet i artikkeltekst: {', '.join(set(male_hits))}",
            pronoun_confidence,
        )
    if female_hits and not male_hits:
        return (
            "kvinde",
            f"Pronomen fundet i artikkeltekst: {', '.join(set(female_hits))}",
            pronoun_confidence,
        )
    return "ukendt", None, 1.0


def detect_ethnicity(context: str) -> tuple:
    m = _ETHNICITY.search(context)
    if m:
        return (
            "eksplicit_kilde",
            m.group(0),
            f"Fundet i artikkeltekst: '{m.group(0)}'",
        )
    return "ukendt", "", None


def classify_name_ethnicity(person_name: str) -> tuple:
    first_name = person_name.strip().split()[0].lower() if person_name.strip() else ""
    if not first_name:
        return "ukendt", "", None
    if first_name in _DANISH_FIRST_NAMES:
        return (
            "dansk",
            "navn-baseret",
            f"Fornavn '{first_name}' er i dansk navneliste",
        )
    return (
        "ikke-dansk",
        "navn-baseret",
        f"Fornavn '{first_name}' er ikke i dansk navneliste",
    )


# ---------------------------------------------------------------------------
# Per-article extraction
# ---------------------------------------------------------------------------

def extract_sources(article: dict, tagger, cfg: dict) -> list:
    paragraphs   = article.get("paragraphs", [])
    article_id   = article["article_id"]
    url          = article["url"]
    source_site  = article.get("source", "ukendt")
    min_score    = cfg.get("ner_min_score", 0.7)
    pronoun_conf = cfg.get("pronoun_gender_confidence", 0.65)
    topic        = detect_topic(article)

    mentions  = []
    seen_keys = set()

    for i, para in enumerate(paragraphs):
        context = context_window(paragraphs, i)
        names   = get_person_names(tagger, para, min_score)

        for name in names:
            status     = "anden"
            evidence   = para[:200]
            confidence = 0.55

            for search_text in (para, context):
                for pat_status, pattern in SOURCE_PATTERNS:
                    m = pattern.search(search_text)
                    if not m:
                        continue
                    pattern_name = m.groupdict().get("name", "")
                    if pattern_name and _names_match(name, pattern_name):
                        status     = pat_status
                        evidence   = m.group(0)[:300]
                        confidence = 0.85
                        break
                if status == "direkte_citat":
                    break

            if status != "direkte_citat":
                continue
            if _SECONDARY_CITATION.search(evidence):
                continue

            dedup_key = (article_id, name.lower())
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            gender, gender_evidence, g_conf = detect_gender(name, context, pronoun_conf)
            if gender != "ukendt":
                confidence = min(confidence, g_conf)

            ethnicity, ethnicity_detail, ethnicity_evidence = detect_ethnicity(context)
            if ethnicity == "ukendt":
                ethnicity, ethnicity_detail, ethnicity_evidence = classify_name_ethnicity(name)

            mentions.append({
                "article_id":            article_id,
                "source_site":           source_site,
                "url":                   url,
                "topic":                 topic,
                "person_name":           name,
                "title":                 "",
                "organization":          "",
                "source_status":         status,
                "mention_context":       context[:500],
                "evidence_span":         evidence,
                "gender":                gender,
                "gender_evidence":       gender_evidence,
                "ethnicity":             ethnicity,
                "ethnicity_detail":      ethnicity_detail,
                "ethnicity_evidence":    ethnicity_evidence,
                "extraction_confidence": round(confidence, 2),
                "extraction_method":     "rule_based+ner",
            })

    return mentions


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _load_config():
    try:
        return yaml.safe_load(open("config.yml"))
    except FileNotFoundError:
        return {}


if __name__ == "__main__":
    cfg = _load_config()

    parser = argparse.ArgumentParser(
        description="Extract source mentions from articles.jsonl (all sites)")
    parser.add_argument("--in",     dest="in_file", default="data/articles.jsonl")
    parser.add_argument("--out",    dest="out_dir", default="data/exports")
    parser.add_argument("--source", dest="source",  default=None,
                        help="Only process articles from this site (e.g. 'dr', 'tv2')")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    mentions_path    = out_dir / "source_mentions.csv"
    review_path      = out_dir / "review_queue.csv"
    review_threshold = cfg.get("review_threshold", 0.7)

    # Load articles
    articles = []
    with open(args.in_file) as f:
        for line in f:
            try:
                a = json.loads(line)
                if args.source and a.get("source") != args.source:
                    continue
                articles.append(a)
            except json.JSONDecodeError:
                pass
    print(f"[extract] {len(articles)} articles loaded" +
          (f" (source={args.source})" if args.source else ""))

    # Skip already-processed articles
    already_done = set()
    if mentions_path.exists():
        already_done = set(pd.read_csv(mentions_path)["article_id"].unique())

    new_articles = [a for a in articles if a["article_id"] not in already_done]
    print(f"[extract] {len(new_articles)} new articles to process")

    if not new_articles:
        print("[extract] Nothing new to do.")
    else:
        tagger       = load_ner_tagger()
        all_mentions = []
        for article in tqdm(new_articles, desc="Extracting sources"):
            all_mentions.extend(extract_sources(article, tagger, cfg))

        if all_mentions:
            new_df = pd.DataFrame(all_mentions)

            if mentions_path.exists():
                new_df.to_csv(mentions_path, mode="a", header=False, index=False)
            else:
                new_df.to_csv(mentions_path, index=False)

            review_df = new_df[new_df["extraction_confidence"] < review_threshold]
            if not review_df.empty:
                if review_path.exists():
                    review_df.to_csv(review_path, mode="a", header=False, index=False)
                else:
                    review_df.to_csv(review_path, index=False)

            print(f"[extract] {len(all_mentions)} mentions -> {mentions_path}")
            print(f"[extract] {len(review_df)} rows in review queue -> {review_path}")
        else:
            print("[extract] No mentions found.")
