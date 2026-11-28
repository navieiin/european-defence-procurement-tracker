"""
CPV-first procurement dashboard. Reads data/pipeline.duckdb directly
(tables built by `python pipeline.py transform`).

    .venv\\Scripts\\python.exe -m streamlit run app.py

Counting rule: every number is a count of DISTINCT notices, so a notice
with several matching CPV codes is counted once.
"""

from datetime import date

import duckdb
import pandas as pd
import plotly.express as px
import pycountry
import streamlit as st

from src.config import load_config
from src.db import database_location

# Validated categorical palette (dataviz reference palette, light mode),
# assigned in this fixed order, never cycled.
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100",
          "#e87ba4", "#008300", "#6250d6", "#e34948"]
MAX_SERIES = len(SERIES)
INK, MUTED, GRID = "#0b0b0b", "#52514e", "#e6e5e1"
TED_URL = "https://ted.europa.eu/en/notice/-/detail/{}"

st.set_page_config(page_title="EU procurement (TED)", layout="wide")


# --------------------------------------------------
# Database access
# --------------------------------------------------

@st.cache_resource
def connection():
    return duckdb.connect(database_location(load_config()), read_only=True)


@st.cache_data(show_spinner=False)
def query(sql, params=(), frames=()):
    """frames: ((name, DataFrame as records tuple), ...) registered as tables."""
    cur = connection().cursor()
    for name, records, columns in frames:
        cur.register(name, pd.DataFrame(list(records), columns=list(columns)))
    return cur.execute(sql, list(params)).df()


def country_name(code):
    found = pycountry.countries.get(alpha_3=code) if code else None
    return found.name if found else (code or "Unknown")


def cpv_prefix(code):
    """Codes are hierarchical by digits: 35600000 (group) covers 356*."""
    return code[:max(2, len(code.rstrip("0")))]


def style(fig, height=380):
    fig.update_layout(
        template="plotly_white", height=height,
        margin=dict(l=10, r=10, t=40, b=10),
        font=dict(color=INK), legend_title_text="",
        hoverlabel=dict(bgcolor="white"),
    )
    fig.update_xaxes(gridcolor=GRID, linecolor=GRID, title_font_color=MUTED)
    fig.update_yaxes(gridcolor=GRID, linecolor=GRID, title_font_color=MUTED)
    return fig


def show_with_data(fig, data):
    st.plotly_chart(fig, width="stretch")
    with st.expander("Show data"):
        st.dataframe(data, width="stretch", hide_index=True)


try:
    connection()
except duckdb.Error as error:
    st.error(f"Cannot open the database: {error}\n\nIf ingestion or transform "
             "is running, wait for it to finish and reload.")
    st.stop()

reference = query("SELECT cpv_code, description, level FROM cpv_reference")
descriptions = dict(zip(reference.cpv_code, reference.description))
_bounds = query("SELECT min(publication_date) lo, max(publication_date) hi "
                "FROM notices").iloc[0]


class bounds:
    lo = pd.Timestamp(_bounds.lo).date()
    hi = pd.Timestamp(_bounds.hi).date()


def cpv_label(code):
    return f"{code} – {descriptions.get(code, 'unknown code')}"


# --------------------------------------------------
# Sidebar filters
# --------------------------------------------------

st.sidebar.header("Filters")

picked = st.sidebar.date_input(
    "Publication date", (bounds.lo, bounds.hi),
    min_value=bounds.lo, max_value=bounds.hi)
start, end = (picked if isinstance(picked, (tuple, list)) and len(picked) == 2
              else (bounds.lo, bounds.hi))

st.sidebar.subheader("CPV classification")
divisions = reference[reference.level == "division"].cpv_code.tolist()
chosen_divisions = st.sidebar.multiselect(
    "Division", divisions, format_func=cpv_label)
groups = reference[(reference.level == "group")
                   & reference.cpv_code.str[:2].isin(
                       [d[:2] for d in chosen_divisions])].cpv_code.tolist()
chosen_groups = st.sidebar.multiselect(
    "Group (within chosen divisions)", groups, format_func=cpv_label,
    disabled=not chosen_divisions)

search_text = st.sidebar.text_input("Search CPV by code or words",
                                    placeholder="e.g. ammunition, 3533")
matches = []
if search_text.strip():
    words = search_text.strip().lower()
    hit = reference[reference.cpv_code.str.startswith(words)
                    | reference.description.str.lower().str.contains(
                        words, regex=False, na=False)]
    matches = hit.cpv_code.head(200).tolist()
# Keep earlier picks selectable when the search text changes
already_chosen = st.session_state.get("chosen_codes", [])
chosen_codes = st.sidebar.multiselect(
    "Add classes / categories / codes",
    sorted(set(matches) | set(already_chosen)),
    format_func=cpv_label, key="chosen_codes")

# Final selection: groups replace their division; codes are added
selection = list(chosen_groups)
covered = {g[:2] for g in chosen_groups}
selection += [d for d in chosen_divisions if d[:2] not in covered]
selection += [c for c in chosen_codes if c not in selection]

st.sidebar.subheader("Other filters")
countries = query("SELECT DISTINCT buyer_country FROM notices "
                  "WHERE buyer_country IS NOT NULL").buyer_country.tolist()
chosen_countries = st.sidebar.multiselect(
    "Buyer country", sorted(countries, key=country_name),
    format_func=country_name)
buyer_text = st.sidebar.text_input("Buyer name contains")
title_text = st.sidebar.text_input("Title contains")
form_types = query("SELECT DISTINCT form_type FROM notices "
                   "WHERE form_type IS NOT NULL ORDER BY 1").form_type.tolist()
chosen_forms = st.sidebar.multiselect("Notice form type", form_types)
exclude_registers = st.sidebar.checkbox(
    "Exclude business-register notices (form 'bri', not procurement)",
    value=True)

# Defence classification (research filter from `pipeline.py classify`)
CATEGORIES = {
    "1_military": "Military (CPV)",
    "2_defence_related": "Defence buyer / directive",
    "3_security_dual_use": "Security / dual-use (review)",
    "4_mentions_defence": "Mentions defence only (review)",
    "none": "No defence evidence",
}
CATEGORY_COLOURS = {label: SERIES[i] for i, label in
                    enumerate(CATEGORIES.values())}
has_defence = bool(len(query(
    "SELECT 1 FROM information_schema.tables "
    "WHERE table_name = 'notice_defence'")))
chosen_categories = []
if has_defence:
    st.sidebar.subheader("Defence classification")
    chosen_categories = st.sidebar.multiselect(
        "Only notices in these categories (empty = all notices)",
        list(CATEGORIES), format_func=CATEGORIES.get)


def where_clause(include_cpv=True, include_defence=True):
    parts = ["n.publication_date BETWEEN ? AND ?"]
    params = [start, end]
    if chosen_countries:
        parts.append(f"n.buyer_country IN ({','.join('?' * len(chosen_countries))})")
        params += chosen_countries
    if buyer_text.strip():
        parts.append("array_to_string(n.buyer_names, ' | ') ILIKE ?")
        params.append(f"%{buyer_text.strip()}%")
    if title_text.strip():
        parts.append("n.title ILIKE ?")
        params.append(f"%{title_text.strip()}%")
    if chosen_forms:
        parts.append(f"n.form_type IN ({','.join('?' * len(chosen_forms))})")
        params += chosen_forms
    if exclude_registers:
        parts.append("n.form_type IS DISTINCT FROM 'bri'")
    if include_cpv and selection:
        ors = " OR ".join("starts_with(c.cpv_code, ?)" for _ in selection)
        parts.append("EXISTS (SELECT 1 FROM notice_cpv c WHERE "
                     f"c.publication_number = n.publication_number AND ({ors}))")
        params += [cpv_prefix(code) for code in selection]
    if include_defence and chosen_categories:
        marks = ",".join("?" * len(chosen_categories))
        parts.append("n.publication_number IN (SELECT publication_number "
                     f"FROM notice_defence WHERE category IN ({marks}))")
        params += chosen_categories
    return " AND ".join(parts), tuple(params)


WHERE, PARAMS = where_clause()

# --------------------------------------------------
# Header
# --------------------------------------------------

st.title("European public procurement (TED)")
st.caption(
    f"Data: {bounds.lo} to {bounds.hi}. All counts are distinct notices; a "
    "notice with several matching CPV codes counts once. CPV selection: "
    + ("; ".join(cpv_label(c) for c in selection) if selection else "all codes"))

(tab_overview, tab_defence, tab_cpv, tab_country, tab_buyer,
 tab_notices) = st.tabs(["Overview", "Defence", "CPV comparison",
                         "Countries", "Buyers", "Notices"])

# --------------------------------------------------
# Overview
# --------------------------------------------------

with tab_overview:
    kpi = query(f"""
        SELECT count(*) AS notices,
               count(DISTINCT n.buyer_names[1]) AS buyers,
               count(DISTINCT n.buyer_country) AS countries
        FROM notices n WHERE {WHERE}""", PARAMS).iloc[0]
    a, b, c = st.columns(3)
    a.metric("Notices", f"{kpi.notices:,}")
    b.metric("Buyers (by name)", f"{kpi.buyers:,}")
    c.metric("Buyer countries", f"{kpi.countries:,}")

    monthly = query(f"""
        SELECT date_trunc('month', n.publication_date) AS month,
               count(*) AS notices
        FROM notices n WHERE {WHERE} GROUP BY 1 ORDER BY 1""", PARAMS)
    fig = px.line(monthly, x="month", y="notices",
                  title="Notices published per month",
                  color_discrete_sequence=SERIES[:1])
    fig.update_traces(line_width=2)
    show_with_data(style(fig), monthly)

    if bounds.hi.day < 28:
        st.caption(f"The last month is incomplete (data up to {bounds.hi}).")

# --------------------------------------------------
# Defence
# --------------------------------------------------

MILITARY_GROUPS = {
    "353": "Weapons & ammunition", "354": "Military vehicles",
    "355": "Warships", "356": "Military aircraft & missiles",
    "357": "Military electronics", "734": "Military R&D / testing",
    "506": "Repair of military items", "other": "Other military codes",
}


def share_chart(frame, column, title):
    """Percent split of `column` for defence vs other notices."""
    frame["share"] = 100 * frame.notices / frame.groupby("group").notices.transform("sum")
    fig = px.bar(frame, x="share", y=column, color="group", barmode="group",
                 orientation="h", title=title,
                 color_discrete_sequence=SERIES[:2],
                 category_orders={"group": ["Defence", "Other procurement"]},
                 labels={"share": "% of notices in group", column: ""})
    fig.update_traces(marker_cornerradius=4)
    fig.update_layout(legend=dict(orientation="h", y=-0.15))
    show_with_data(style(fig, 420), frame)


with tab_defence:
    if not has_defence:
        st.info("Run `python pipeline.py classify` to build the defence "
                "classification.")
    else:
        st.caption(
            "Classification is a transparent research filter, not an official "
            "label: 1 = military CPV codes; 2 = defence buyer or Directive "
            "2009/81/EC; 3 = security/police/emergency codes; 4 = the notice "
            "text mentions defence terms (TED full-text search) with no other "
            "evidence. Categories 3 and 4 need review.")
        defence_set = st.multiselect(
            "Count as defence", list(CATEGORIES)[:4],
            default=["1_military", "2_defence_related"],
            format_func=CATEGORIES.get)
        d_where, d_params = where_clause(include_defence=False)
        marks = ",".join("?" * len(defence_set)) or "NULL"
        is_defence = f"d.category IN ({marks})"
        d_params_all = tuple(defence_set) + d_params

        # 1. categories over time
        by_cat = query(f"""
            SELECT date_trunc('month', n.publication_date) AS month,
                   d.category, count(*) AS notices
            FROM notices n JOIN notice_defence d USING (publication_number)
            WHERE {d_where} AND d.category <> 'none'
            GROUP BY ALL ORDER BY month""", d_params)
        by_cat["category"] = by_cat.category.map(CATEGORIES)
        fig = px.line(by_cat, x="month", y="notices", color="category",
                      title="Defence-related notices per month, by category",
                      color_discrete_map=CATEGORY_COLOURS,
                      category_orders={"category": list(CATEGORIES.values())[:4]})
        fig.update_traces(line_width=2)
        fig.update_layout(legend=dict(orientation="h", y=-0.2))
        show_with_data(style(fig, 420), by_cat)

        # 2. defence share by country
        share = query(f"""
            SELECT n.buyer_country AS code, count(*) AS all_notices,
                   count(*) FILTER (WHERE {is_defence}) AS defence_notices
            FROM notices n JOIN notice_defence d USING (publication_number)
            WHERE {d_where} GROUP BY 1""",
            d_params_all)
        share = share[share.defence_notices > 0]
        share["country"] = share.code.map(country_name)
        share["defence_share_pct"] = (100 * share.defence_notices
                                      / share.all_notices).round(2)
        top = share.sort_values("defence_notices", ascending=False).head(25)
        fig = px.bar(top.sort_values("defence_share_pct"),
                     x="defence_share_pct", y="country", orientation="h",
                     title="Defence share of all procurement notices "
                           "(25 countries with most defence notices)",
                     hover_data=["defence_notices", "all_notices"],
                     color_discrete_sequence=SERIES[:1],
                     labels={"defence_share_pct": "% of the country's notices",
                             "country": ""})
        fig.update_traces(marker_cornerradius=4)
        show_with_data(style(fig, 640),
                       share.sort_values("defence_notices", ascending=False)
                       [["country", "defence_notices", "all_notices",
                         "defence_share_pct"]])

        # 3. what is bought: military CPV groups per month
        group_case = " ".join(
            f"WHEN starts_with(c.cpv_code, '{p}') THEN '{label}'"
            for p, label in MILITARY_GROUPS.items() if p != "other")
        bought = query(f"""
            SELECT date_trunc('month', n.publication_date) AS month,
                   CASE {group_case} ELSE '{MILITARY_GROUPS['other']}' END
                       AS military_group,
                   count(DISTINCT n.publication_number) AS notices
            FROM notices n
            JOIN notice_defence d USING (publication_number)
            JOIN notice_cpv c USING (publication_number)
            WHERE {d_where} AND d.category = '1_military'
              AND list_contains(d.military_cpv_codes, c.cpv_code)
            GROUP BY ALL ORDER BY month""", d_params)
        fig = px.line(bought, x="month", y="notices", color="military_group",
                      title="What is bought: military CPV groups per month "
                            "(category 1 notices)",
                      color_discrete_sequence=SERIES,
                      category_orders={"military_group":
                                       list(MILITARY_GROUPS.values())})
        fig.update_traces(line_width=2)
        fig.update_layout(legend=dict(orientation="h", y=-0.2))
        show_with_data(style(fig, 440), bought)

        # 4. who buys
        st.subheader("Top defence buyers")
        buyers_d = query(f"""
            SELECT n.buyer_names[1] AS buyer, n.buyer_country AS country,
                   count(*) AS notices,
                   count(*) FILTER (WHERE d.category = '1_military')
                       AS military_cpv_notices,
                   max(n.publication_date) AS latest
            FROM notices n JOIN notice_defence d USING (publication_number)
            WHERE {d_where} AND {is_defence} AND n.buyer_names[1] IS NOT NULL
            GROUP BY 1, 2 ORDER BY notices DESC LIMIT 50""",
            d_params + tuple(defence_set))
        buyers_d["country"] = buyers_d.country.map(country_name)
        st.dataframe(buyers_d, width="stretch", hide_index=True)

        # 5. how it is bought, and notice stage
        def split(column):
            return query(f"""
                SELECT CASE WHEN {is_defence} THEN 'Defence'
                            ELSE 'Other procurement' END AS "group",
                       coalesce(n.{column}, 'not stated') AS {column},
                       count(*) AS notices
                FROM notices n JOIN notice_defence d USING (publication_number)
                WHERE {d_where} GROUP BY ALL""", d_params_all)

        left, right = st.columns(2)
        with left:
            share_chart(split("procedure_type"), "procedure_type",
                        "How it is bought: procedure type")
        with right:
            share_chart(split("form_type"), "form_type",
                        "Notice stage: planning, competition, result")
        directive = query(f"""
            SELECT count(*) FILTER (WHERE d.defence_directive) AS directive,
                   count(*) AS total
            FROM notices n JOIN notice_defence d USING (publication_number)
            WHERE {d_where} AND {is_defence}""",
            d_params + tuple(defence_set)).iloc[0]
        if directive.total:
            st.markdown(
                f"**{directive.directive:,} of {directive.total:,} defence "
                f"notices ({100 * directive.directive / directive.total:.1f}%) "
                "use the Defence and Security Directive 2009/81/EC.**")

# --------------------------------------------------
# CPV comparison
# --------------------------------------------------

with tab_cpv:
    if not selection:
        st.info("Choose CPV divisions, groups or codes in the sidebar to "
                "compare them. Below: the largest divisions for the current "
                "filters.")
    else:
        shown = selection[:MAX_SERIES]
        if len(selection) > MAX_SERIES:
            st.warning(f"Only the first {MAX_SERIES} selected CPV items are "
                       "drawn as lines; the table and totals use all of them.")
        sel = tuple((cpv_label(code), cpv_prefix(code)) for code in selection)
        base_where, base_params = where_clause(include_cpv=False)
        per_item = query(f"""
            WITH base AS (SELECT n.publication_number, n.publication_date
                          FROM notices n WHERE {base_where})
            SELECT s.item,
                   date_trunc('month', b.publication_date) AS month,
                   count(DISTINCT b.publication_number) AS notices
            FROM base b
            JOIN notice_cpv c USING (publication_number)
            JOIN sel s ON starts_with(c.cpv_code, s.prefix)
            GROUP BY ALL ORDER BY month""",
            base_params, frames=(("sel", sel, ("item", "prefix")),))

        labels = [cpv_label(code) for code in shown]
        fig = px.line(per_item[per_item.item.isin(labels)], x="month",
                      y="notices", color="item",
                      category_orders={"item": labels},
                      color_discrete_sequence=SERIES,
                      title="Notices per month by selected CPV item")
        fig.update_traces(line_width=2)
        fig.update_layout(legend=dict(orientation="h", y=-0.2))
        totals = (per_item.groupby("item", as_index=False)["notices"].sum()
                  .sort_values("notices", ascending=False))
        show_with_data(style(fig, 440), totals)

        overall = query(f"SELECT count(*) AS n FROM notices n WHERE {WHERE}",
                        PARAMS).n[0]
        st.markdown(
            f"**{overall:,} distinct notices match at least one selected "
            f"item.** The per-item totals add up to "
            f"{int(totals.notices.sum()):,} because a notice can carry codes "
            "from several selected items.")

    divisions_df = query(f"""
        SELECT left(c.cpv_code, 2) || '000000' AS division,
               count(DISTINCT n.publication_number) AS notices
        FROM notices n JOIN notice_cpv c USING (publication_number)
        WHERE {WHERE} GROUP BY 1 ORDER BY 2 DESC LIMIT 15""", PARAMS)
    divisions_df["division"] = divisions_df.division.map(cpv_label)
    fig = px.bar(divisions_df.sort_values("notices"), x="notices",
                 y="division", orientation="h",
                 title="Top CPV divisions (distinct notices)",
                 color_discrete_sequence=SERIES[:1])
    fig.update_traces(marker_cornerradius=4)
    fig.update_yaxes(title="")
    show_with_data(style(fig, 480), divisions_df)

# --------------------------------------------------
# Countries
# --------------------------------------------------

with tab_country:
    by_country = query(f"""
        SELECT n.buyer_country AS code, count(*) AS notices
        FROM notices n WHERE {WHERE} GROUP BY 1 ORDER BY 2 DESC""", PARAMS)
    by_country["country"] = by_country.code.map(country_name)
    top = by_country.head(30).sort_values("notices")
    fig = px.bar(top, x="notices", y="country", orientation="h",
                 title="Notices by buyer country (top 30)",
                 color_discrete_sequence=SERIES[:1])
    fig.update_traces(marker_cornerradius=4)
    fig.update_yaxes(title="")
    show_with_data(style(fig, 720), by_country[["country", "code", "notices"]])

# --------------------------------------------------
# Buyers
# --------------------------------------------------

with tab_buyer:
    st.caption("Buyers are grouped by exact name and country as published; "
               "the same organisation can appear under name variants.")
    buyers = query(f"""
        SELECT n.buyer_names[1] AS buyer, n.buyer_country AS country,
               count(*) AS notices, max(n.publication_date) AS latest
        FROM notices n WHERE {WHERE} AND n.buyer_names[1] IS NOT NULL
        GROUP BY 1, 2 ORDER BY notices DESC LIMIT 100""", PARAMS)
    buyers["country"] = buyers.country.map(country_name)
    st.dataframe(buyers, width="stretch", hide_index=True)

# --------------------------------------------------
# Notices
# --------------------------------------------------

with tab_notices:
    notices = query(f"""
        SELECT n.publication_date AS date, n.title,
               array_to_string(n.buyer_names, '; ') AS buyer,
               n.buyer_country AS country, n.form_type AS form,
               array_to_string(n.cpv_codes, ', ') AS cpv_codes,
               n.publication_number
        FROM notices n WHERE {WHERE}
        ORDER BY n.publication_date DESC, n.publication_number LIMIT 1000""",
        PARAMS)
    notices["link"] = notices.publication_number.map(TED_URL.format)
    st.caption("Most recent 1,000 matching notices.")
    st.dataframe(
        notices, width="stretch", hide_index=True,
        column_config={"link": st.column_config.LinkColumn(
            "TED", display_text="open")})
