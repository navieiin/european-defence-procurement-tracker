"""
European defence procurement tracker

Run:  python -m streamlit run dashboard.py
Data: notices.parquet (created by build_database.py)
"""

import re
import unicodedata
from datetime import date

import pandas as pd
import plotly.express as px
import streamlit as st

DATA_FILE = "notices.parquet"
TED_URL = "https://ted.europa.eu/en/notice/-/detail/"

CATEGORY_LABELS = {
    "1_core_defence_cpv": "Core defence (CPV)",
    "2_defence_buyer_other": "Defence buyer, other purchases",
    "3_defence_directive_other_buyer": "Defence directive, other buyer",
    "4_civil_security_cpv": "Civil security (CPV)",
    "5_unclear_review_needed": "Unclear",
}
CATEGORY_COLORS = {
    "Core defence (CPV)": "#1f4e79",
    "Defence buyer, other purchases": "#5b9bd5",
    "Defence directive, other buyer": "#70ad47",
    "Civil security (CPV)": "#ed7d31",
    "Unclear": "#bfbfbf",
}
PROCEDURE_LABELS = {
    "open": "Open",
    "restricted": "Restricted",
    "neg-w-call": "Negotiated, with call",
    "neg-wo-call": "Negotiated, no call (direct)",
    "comp-dial": "Competitive dialogue",
    "innovation": "Innovation partnership",
    "oth-single": "Other, single stage",
    "oth-mult": "Other, multiple stage",
}

# Title words that signal a framework agreement (first pass, matched after
# accents are removed). Framework "values" are often ceilings, not spending.
FRAMEWORK_PATTERN = re.compile(
    r"acuerdo marco|\bam para\b|framework|accord[- ]cadre|rahmenvertrag|"
    r"rahmenvereinbarung|umowa ramowa|accordo quadro|raamovereenkomst|"
    r"ramavtal|rammeavtale|rammeaftale|puitesopimus|pamatnolig|"
    r"acord[- ]cadru|okvirni sporazum|ramcov|keretmegallapodas",
    re.IGNORECASE,
)

st.set_page_config(page_title="European defence procurement tracker",
                   layout="wide")


# --------------------------------------------------
# Helpers
# --------------------------------------------------

def strip_accents(text):
    decomposed = unicodedata.normalize("NFKD", str(text))
    return "".join(c for c in decomposed if not unicodedata.combining(c))


@st.cache_data
def load_data():
    df = pd.read_parquet(DATA_FILE)
    df["publication_date"] = pd.to_datetime(df["publication_date"])
    df["year"] = df["publication_date"].dt.year
    df["month_num"] = df["publication_date"].dt.month
    df["primary_country"] = df["country"].str.split(" | ", regex=False).str[0]
    df["ted_url"] = TED_URL + df["publication_number"].astype(str)
    df["category_label"] = df["category"].map(CATEGORY_LABELS).fillna(df["category"])
    df["contract_main"] = (df["contract_nature"].fillna("").str.split("; ")
                           .str[0].replace("", "unknown"))
    df["procedure_label"] = df["procedure_type"].map(PROCEDURE_LABELS) \
        .fillna(df["procedure_type"]).fillna("unknown")
    df["is_framework"] = (df["notice_title"].map(strip_accents)
                          .str.contains(FRAMEWORK_PATTERN, na=False))

    deadlines = df["tender_deadline"].fillna("").str.split("; ").explode().str[:10]
    df["deadline"] = pd.to_datetime(deadlines, errors="coerce").groupby(level=0).max()
    return df


@st.cache_data
def iso3(country_name):
    try:
        import pycountry
        match = pycountry.countries.get(name=country_name)
        return match.alpha_3 if match else None
    except Exception:
        return None


def euro(value):
    if value >= 1e9:
        return f"€{value / 1e9:.1f} bn"
    if value >= 1e6:
        return f"€{value / 1e6:.0f} m"
    return f"€{value:,.0f}"


def top_n(series, n=15):
    return series.value_counts().head(n).rename_axis("name").reset_index(name="count")


def hbar(data, title, x="count"):
    fig = px.bar(data, x=x, y="name", orientation="h", title=title)
    fig.update_yaxes(autorange="reversed", title=None)
    fig.update_xaxes(title=None)
    fig.update_layout(margin=dict(l=0, r=0, t=40, b=0), height=460)
    return fig


def monthly_bar(frame, title):
    monthly = frame.groupby(["month", "category_label"]).size().reset_index(name="notices")
    fig = px.bar(monthly, x="month", y="notices", color="category_label",
                 color_discrete_map=CATEGORY_COLORS, title=title,
                 labels={"category_label": "Category"})
    fig.update_layout(margin=dict(l=0, r=0, t=40, b=0), height=380,
                      xaxis_title=None, yaxis_title=None)
    return fig


def split_names(series):
    return (series.fillna("").str.split("; ").explode().str.strip()
            .replace("", pd.NA).dropna())


df = load_data()


# --------------------------------------------------
# Sidebar filters
# --------------------------------------------------

st.sidebar.header("Filters")

min_date = df["publication_date"].min().date()
max_date = df["publication_date"].max().date()
picked = st.sidebar.date_input("Publication date", (min_date, max_date),
                               min_value=min_date, max_value=max_date)
start, end = (picked if isinstance(picked, tuple) and len(picked) == 2
              else (min_date, max_date))

all_labels = [CATEGORY_LABELS[c] for c in CATEGORY_LABELS
              if CATEGORY_LABELS[c] in set(df["category_label"])]
all_labels += sorted(set(df["category_label"]) - set(all_labels))
default_labels = sorted(df.loc[df["in_scope"], "category_label"].unique(),
                        key=all_labels.index)
categories = st.sidebar.multiselect("Categories (default: in scope)",
                                    all_labels, default_labels)

countries = st.sidebar.multiselect(
    "Buyer country", sorted(df["primary_country"].dropna().unique()))
forms = st.sidebar.multiselect("Notice form",
                               sorted(df["form_type"].dropna().unique()))
natures = st.sidebar.multiselect("Contract type",
                                 sorted(df["contract_main"].unique()))
search = st.sidebar.text_input("Search title or buyer")

st.sidebar.subheader("Values")
value_cap = st.sidebar.number_input(
    "Ignore values above (EUR)", min_value=1_000_000, value=1_000_000_000,
    step=100_000_000,
    help="A few notices carry implausible values (ceilings or data-entry "
         "errors worth tens of billions). Values above this cap and under "
         "EUR 100 are left out of the value figures. The notices still count.")
drop_frameworks = st.sidebar.checkbox(
    "Exclude framework agreements from values", value=True,
    help="Framework agreement values are often ceilings, not spending. "
         "Detected from the notice title, so it is a first-pass flag.")

f = df[(df["publication_date"].dt.date >= start)
       & (df["publication_date"].dt.date <= end)
       & (df["category_label"].isin(categories))]
if countries:
    f = f[f["primary_country"].isin(countries)]
if forms:
    f = f[f["form_type"].isin(forms)]
if natures:
    f = f[f["contract_main"].isin(natures)]
if search:
    f = f[f["notice_title"].str.contains(search, case=False, na=False)
          | f["buyer"].str.contains(search, case=False, na=False)]


# --------------------------------------------------
# Header and KPIs
# --------------------------------------------------

st.title("European defence procurement tracker")
st.caption(f"Notices published on TED (Tenders Electronic Daily), {min_date} to "
           f"{max_date}. Categories are a first-pass classification.")

if f.empty:
    st.warning("No notices match these filters.")
    st.stop()

eur_all = f[(f["total_value_currency"] == "EUR") & (f["total_value"] >= 100)]
eur = eur_all[eur_all["total_value"] <= value_cap]
if drop_frameworks:
    eur = eur[~eur["is_framework"]]
excluded_values = len(eur_all) - len(eur)
tender_value = eur.loc[eur["form_type"] == "competition", "total_value"].sum()
award_value = eur.loc[eur["form_type"] == "result", "total_value"].sum()

c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Notices", f"{len(f):,}")
c2.metric("Buyers", f"{f['buyer'].nunique():,}")
c3.metric("Countries", f"{f['primary_country'].nunique():,}")
c4.metric("Tenders (EUR)", euro(tender_value),
          help="Total value on tender notices published in EUR. Other "
               "currencies are not converted yet. Indicative only.")
c5.metric("Awards (EUR)", euro(award_value),
          help="Total value on result notices published in EUR. Other "
               "currencies are not converted yet. Indicative only.")
if excluded_values:
    st.caption(f"{excluded_values:,} notices with EUR values are left out of the "
               "two value figures (above the cap, under EUR 100"
               + (", or framework agreements" if drop_frameworks else "") + ").")

tabs = st.tabs(["Overview", "Countries", "Buyers", "Awards and values",
                "Open tenders", "Notices", "About the data"])
tab_over, tab_country, tab_buyer, tab_award, tab_open, tab_data, tab_about = tabs


# --------------------------------------------------
# Overview
# --------------------------------------------------

with tab_over:
    st.plotly_chart(monthly_bar(f, "Notices per month"), width="stretch")

    if f["year"].nunique() > 1:
        yoy = (f.groupby(["year", "month_num"]).size()
               .reset_index(name="notices"))
        yoy["year"] = yoy["year"].astype(str)
        fig = px.line(yoy, x="month_num", y="notices", color="year", markers=True,
                      title="Year on year (the latest year may be incomplete)")
        fig.update_xaxes(tickmode="array", tickvals=list(range(1, 13)),
                         ticktext=["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                                   "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
                         title=None)
        fig.update_layout(margin=dict(l=0, r=0, t=40, b=0), height=340,
                          yaxis_title=None)
        st.plotly_chart(fig, width="stretch")

    left, right = st.columns(2)
    left.plotly_chart(hbar(top_n(split_names(f["cpv_descriptions"])),
                           "Top CPV categories (a notice can have several)"),
                      width="stretch")
    right.plotly_chart(hbar(top_n(f["contract_main"]), "Contract type"),
                       width="stretch")


# --------------------------------------------------
# Countries
# --------------------------------------------------

with tab_country:
    by_country = f.groupby("primary_country").size().reset_index(name="notices")
    by_country["iso3"] = by_country["primary_country"].map(iso3)
    mapped = by_country.dropna(subset=["iso3"])
    if not mapped.empty:
        fig = px.choropleth(mapped, locations="iso3", color="notices",
                            hover_name="primary_country", scope="europe",
                            title="Notices by buyer country")
        fig.update_layout(margin=dict(l=0, r=0, t=40, b=0), height=450)
        st.plotly_chart(fig, width="stretch")

    summary = f.groupby("primary_country").agg(
        notices=("publication_number", "count"),
        buyers=("buyer", "nunique"),
        core_share=("category", lambda s: (s == "1_core_defence_cpv").mean() * 100),
        direct_award_share=("procedure_type",
                            lambda s: (s == "neg-wo-call").mean() * 100),
    )
    awards_by_country = (eur[eur["form_type"] == "result"]
                         .groupby("primary_country")["total_value"].sum() / 1e6)
    summary["awards_eur_m"] = awards_by_country
    summary = summary.sort_values("notices", ascending=False).reset_index()
    st.subheader("Country comparison")
    st.dataframe(
        summary, width="stretch", hide_index=True,
        column_config={
            "primary_country": "Country",
            "notices": "Notices",
            "buyers": "Buyers",
            "core_share": st.column_config.NumberColumn(
                "Core defence share (%)", format="%.0f"),
            "direct_award_share": st.column_config.NumberColumn(
                "No-call procedures (%)", format="%.0f",
                help="Share of notices using a negotiated procedure without "
                     "a prior call for competition."),
            "awards_eur_m": st.column_config.NumberColumn(
                "Awards (EUR m)", format="%.0f"),
        })
    st.plotly_chart(hbar(top_n(f["primary_country"]), "Top countries"),
                    width="stretch")


# --------------------------------------------------
# Buyers
# --------------------------------------------------

with tab_buyer:
    st.plotly_chart(hbar(top_n(f["buyer"], 20), "Top buyers"), width="stretch")

    st.subheader("Buyer profile")
    ranked = f["buyer"].value_counts().index.tolist()[:1000]
    chosen = st.selectbox("Choose a buyer (most active first)", ranked)
    b = f[f["buyer"] == chosen]
    b_eur = eur[eur["buyer"] == chosen]

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Notices", f"{len(b):,}")
    k2.metric("Country", b["primary_country"].mode().iat[0])
    k3.metric("Awards (EUR)",
              euro(b_eur.loc[b_eur["form_type"] == "result", "total_value"].sum()))
    k4.metric("Latest notice", str(b["publication_date"].max().date()))

    left, right = st.columns(2)
    left.plotly_chart(monthly_bar(b, "Notices per month"), width="stretch")
    right.plotly_chart(hbar(top_n(split_names(b["cpv_descriptions"]), 10),
                            "What it buys (CPV)"), width="stretch")
    winners = split_names(b.loc[b["form_type"] == "result", "winners"])
    if not winners.empty:
        st.plotly_chart(hbar(top_n(winners, 10), "Most frequent winners"),
                        width="stretch")
    st.dataframe(
        b.sort_values("publication_date", ascending=False)
        [["publication_date", "notice_title", "form_type", "category_label",
          "total_value", "total_value_currency", "ted_url"]].head(25),
        width="stretch", hide_index=True,
        column_config={
            "ted_url": st.column_config.LinkColumn("TED notice", display_text="Open"),
            "publication_date": st.column_config.DateColumn("Published"),
        })


# --------------------------------------------------
# Awards and values
# --------------------------------------------------

with tab_award:
    st.caption("Winners are only available on recent notices (the newer eForms "
               "format). Values are in EUR only and use the sidebar cap.")
    results = f[f["form_type"] == "result"]
    winners = split_names(results["winners"])

    left, right = st.columns(2)
    if winners.empty:
        left.info("No winner names in the selected notices.")
    else:
        left.plotly_chart(hbar(top_n(winners, 15), "Most frequent winners (contracts won)"),
                          width="stretch")
    proc = top_n(f["procedure_label"], 10)
    right.plotly_chart(hbar(proc, "Procedure types"), width="stretch")

    eur_res = eur[eur["form_type"] == "result"]
    if not eur_res.empty:
        fig = px.histogram(eur_res, x="total_value", nbins=40, log_x=True,
                           title="Distribution of award values (EUR, log scale)")
        fig.update_layout(margin=dict(l=0, r=0, t=40, b=0), height=340,
                          xaxis_title=None, yaxis_title="Notices")
        st.plotly_chart(fig, width="stretch")

        med = (eur_res.groupby("contract_main")["total_value"].median()
               .rename_axis("name").reset_index(name="median_value"))
        fig = hbar(med, "Median award value by contract type (EUR)", x="median_value")
        fig.update_xaxes(tickformat=".2s")
        fig.update_layout(height=260)
        st.plotly_chart(fig, width="stretch")

        st.subheader("Largest awards in view")
        st.dataframe(
            eur_res.nlargest(20, "total_value")
            [["publication_date", "buyer", "primary_country", "notice_title",
              "total_value", "winners", "ted_url"]],
            width="stretch", hide_index=True,
            column_config={
                "ted_url": st.column_config.LinkColumn("TED notice", display_text="Open"),
                "publication_date": st.column_config.DateColumn("Published"),
                "total_value": st.column_config.NumberColumn("Value (EUR)", format="%.0f"),
            })
    else:
        st.info("No EUR award values in the selected notices.")


# --------------------------------------------------
# Open tenders
# --------------------------------------------------

with tab_open:
    today = pd.Timestamp(date.today())
    st.caption("Tender notices whose submission deadline has not passed. "
               "Deadlines are only available on recent notices.")
    open_tenders = f[(f["form_type"] == "competition") & (f["deadline"] >= today)]
    soon = open_tenders[open_tenders["deadline"] <= today + pd.Timedelta(days=30)]

    o1, o2 = st.columns(2)
    o1.metric("Open tenders", f"{len(open_tenders):,}")
    o2.metric("Closing within 30 days", f"{len(soon):,}")

    if open_tenders.empty:
        st.info("No open tenders in the current selection. Try widening the "
                "filters, or collect more recent data.")
    else:
        st.dataframe(
            open_tenders.sort_values("deadline")
            [["deadline", "buyer", "primary_country", "notice_title",
              "contract_main", "total_value", "total_value_currency", "ted_url"]],
            width="stretch", hide_index=True,
            column_config={
                "deadline": st.column_config.DateColumn("Deadline"),
                "ted_url": st.column_config.LinkColumn("TED notice", display_text="Open"),
            })


# --------------------------------------------------
# Notices
# --------------------------------------------------

with tab_data:
    shown = ["publication_date", "buyer", "primary_country", "notice_title",
             "form_type", "category_label", "total_value", "total_value_currency",
             "winners", "ted_url"]
    limit = 5000
    st.caption(f"{len(f):,} notices match. Showing the newest {min(len(f), limit):,}.")
    st.dataframe(
        f.sort_values("publication_date", ascending=False)[shown].head(limit),
        width="stretch", hide_index=True,
        column_config={
            "ted_url": st.column_config.LinkColumn("TED notice", display_text="Open"),
            "publication_date": st.column_config.DateColumn("Published"),
        })
    st.download_button(
        "Download filtered notices (CSV)",
        f[shown].to_csv(index=False).encode("utf-8-sig"),
        file_name="defence_procurement_filtered.csv", mime="text/csv")


# --------------------------------------------------
# About the data
# --------------------------------------------------

with tab_about:
    st.subheader("Coverage")
    coverage = (df.groupby("month").size().rename("notices").reset_index())
    st.dataframe(coverage, width="stretch", hide_index=True,
                 column_config={"month": "Month", "notices": "Notices collected"})
    st.caption(f"Data built {df['built_at'].max()} with classification rules "
               f"{df['rules_version'].iloc[0]}.")

    st.subheader("How notices are classified")
    st.markdown(
        "- **Core defence (CPV):** the notice uses a military CPV code (weapons, "
        "military vehicles, ships, aircraft, defence services).\n"
        "- **Defence buyer, other purchases:** the buyer looks like a defence "
        "organisation, but the item is not military by CPV (construction, food, "
        "IT and so on).\n"
        "- **Defence directive, other buyer:** published under the EU defence and "
        "security procurement directive by a buyer that is not recognised as "
        "defence.\n"
        "- **Civil security (CPV):** police, fire-fighting and security items.\n"
        "- **Unclear:** none of the above, kept for review.\n\n"
        "The default view shows the first two categories. Rules are matched on "
        "buyer names in many languages and will have gaps.")

    st.subheader("Known limits")
    st.markdown(
        "- Values are only summed for notices published in EUR; other currencies "
        "are not converted yet.\n"
        "- Framework agreements are detected from the title, so the flag is "
        "approximate. Their values are often ceilings, not spending.\n"
        "- Winners, lot values and deadlines exist mainly on recent notices.\n"
        "- A notice with several CPV codes or winners is counted once per code or "
        "name in the CPV and winner charts.")

st.divider()
st.caption("Source: TED (Tenders Electronic Daily), © European Union. "
           "Classification, categories and value summaries are the author's own "
           "analysis of that data, not TED's.")