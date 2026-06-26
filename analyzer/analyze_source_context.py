"""
Analyze source_context column:
  1. Extract short role (role_short) from long descriptions
  2. Visualize distribution with bar chart and wordcloud
"""

import re
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
from wordcloud import WordCloud
from collections import Counter
from pathlib import Path

# ── Paths ────────────────────────────────────────────────────────────────────
BASE = Path(__file__).parent.parent
INPUT = BASE / "data" / "all_sources_complete_only.xlsx"
OUTPUT_EXCEL = BASE / "data" / "all_sources_with_roles.xlsx"
OUTPUT_BAR = BASE / "data" / "roles_barchart.png"
OUTPUT_WC = BASE / "data" / "roles_wordcloud.png"

# ── Regex patterns ────────────────────────────────────────────────────────────

# Parenthetical text, e.g. "(indirekte citeret vedrørende ...)"
PARENS = re.compile(r"\s*\([^)]*\)")

# Temporal modifiers to strip from the front
TEMPORAL = re.compile(
    r"^(tidligere|daværende|nuværende|forhenværende|kommende|fungerende)\s+",
    re.IGNORECASE,
)

# Lands-/organisations-genitiv: "Kroatiens", "USA's", "Dansk Folkepartis" o.l.
# Matches one or two capitalised words ending in 's (with optional apostrophe)
GENITIVE = re.compile(r"^(?:[A-ZÆØÅ]\S*\s+)?[A-ZÆØÅ]\S*['']?s\s+")

# Prepositions that mark the end of the core role
SPLIT_KEYWORDS = re.compile(
    r"\s+(?:i|for|på|af|fra|ved|hos|med|til|som|der)\s+",
    re.IGNORECASE,
)

# Comma before a lowercase letter only — avoids splitting compound titles
# like "Klima-, Energi- og Forsyningsminister" (comma followed by uppercase)
SPLIT_COMMA = re.compile(r",\s+(?=[a-zæøå])")

# Nationality adjectives ending in -sk, e.g. "Amerikansk", "Britisk", "Dansk"
NATIONALITY = re.compile(r"^[A-ZÆØÅ][a-zæøå]+sk\s+", re.IGNORECASE)

# Generic/non-informative roles to exclude from counts and visualisations
NOISE_ROLES = {
    "person", "person nævnt", "personen",
    "en", "en del",
    "mand", "kvinde",
}


def extract_role(text: str) -> str:
    """Return the shortest meaningful role label from a source_context string."""
    if not isinstance(text, str):
        return ""

    text = text.strip().rstrip(".")

    # 1. Remove parenthetical text
    text = PARENS.sub("", text).strip()

    # 2. Strip temporal modifiers
    text = TEMPORAL.sub("", text).strip()

    # 3. Strip country/organisation genitive prefix
    text = GENITIVE.sub("", text).strip()

    # 4. Strip nationality adjective (e.g. "Amerikansk", "Britisk")
    text = NATIONALITY.sub("", text).strip()

    # 5. Find earliest split point (preposition or comma before lowercase)
    m1 = SPLIT_KEYWORDS.search(text)
    m2 = SPLIT_COMMA.search(text)
    cuts = [m.start() for m in (m1, m2) if m is not None]
    role = text[: min(cuts)].strip() if cuts else text.strip()

    # 6. Strip trailing punctuation
    role = re.sub(r"[\s,.\-–]+$", "", role).strip()

    # 7. Capitalize first letter only
    return role[0].upper() + role[1:] if role else ""


# ── Load data ────────────────────────────────────────────────────────────────
print("Laster inn data …")
df = pd.read_excel(INPUT)
print(f"  {len(df):,} rader, {df['source_context'].notna().sum():,} med source_context")

# ── Extract roles ─────────────────────────────────────────────────────────────
df["role_short"] = df["source_context"].apply(extract_role)

# Quick sanity check
print("\nEksempler på ekstraksjon:")
sample = (
    df[["source_context", "role_short"]]
    .dropna(subset=["source_context"])
    .drop_duplicates("source_context")
    .sample(15, random_state=42)
)
for _, row in sample.iterrows():
    print(f"  {row['source_context'][:65]:<65}  →  {row['role_short']}")

# ── Save enriched Excel ───────────────────────────────────────────────────────
print(f"\nLagrer Excel med role_short og frekvenstelling → {OUTPUT_EXCEL.name}")
# Build frequency map from all roles (before noise filtering) for the lookup
_freq_all = df["role_short"].value_counts()
df["role_short_count"] = df["role_short"].map(_freq_all).fillna(0).astype(int)

with pd.ExcelWriter(OUTPUT_EXCEL, engine="openpyxl") as writer:
    df.to_excel(writer, sheet_name="Kilder", index=False)

    # Second sheet: frequency table (noise excluded)
    freq_df = (
        df.loc[~df["role_short"].str.lower().isin(NOISE_ROLES) & (df["role_short"].str.len() > 0)]
        ["role_short"]
        .value_counts()
        .reset_index()
    )
    freq_df.columns = ["rolle", "antall"]
    total = freq_df["antall"].sum()
    freq_df["andel_%"] = (freq_df["antall"] / total * 100).round(1)
    freq_df.to_excel(writer, sheet_name="Rolleoversikt", index=False)

# ── Frequency count (noise roles excluded from visualisations) ───────────────
role_counts = (
    df["role_short"]
    .loc[
        (df["role_short"].str.len() > 0)
        & (~df["role_short"].str.lower().isin(NOISE_ROLES))
    ]
    .value_counts()
)

print(f"\nTopp 20 roller (av {len(role_counts):,} unike):")
print(role_counts.head(20).to_string())

# ── Bar chart: top 25 ─────────────────────────────────────────────────────────
TOP_N = 25
top = role_counts.head(TOP_N)

fig, ax = plt.subplots(figsize=(10, 7))
bars = ax.barh(top.index[::-1], top.values[::-1], color="#2c7bb6", edgecolor="white")

ax.set_xlabel("Antall forekomster", fontsize=12)
ax.set_title(f"Topp {TOP_N} kilderoller i source_context", fontsize=14, fontweight="bold")
ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, _: f"{int(x):,}"))
ax.bar_label(bars, fmt="%d", padding=3, fontsize=9)
ax.spines[["top", "right"]].set_visible(False)
plt.tight_layout()
plt.savefig(OUTPUT_BAR, dpi=150)
plt.close()
print(f"\nSøylediagram lagret → {OUTPUT_BAR.name}")

# ── Wordcloud ─────────────────────────────────────────────────────────────────
freq_dict = role_counts.to_dict()

wc = WordCloud(
    width=1400,
    height=700,
    background_color="white",
    colormap="tab10",
    max_words=150,
    prefer_horizontal=0.85,
    font_path=None,   # bruker systemfont
).generate_from_frequencies(freq_dict)

plt.figure(figsize=(14, 7))
plt.imshow(wc, interpolation="bilinear")
plt.axis("off")
plt.title("Kilderoller — ordsky (størrelse = frekvens)", fontsize=14, fontweight="bold", pad=12)
plt.tight_layout()
plt.savefig(OUTPUT_WC, dpi=150)
plt.close()
print(f"Ordsky lagret         → {OUTPUT_WC.name}")

print("\nFerdig!")
