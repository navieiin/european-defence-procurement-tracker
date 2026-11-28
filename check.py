import pandas as pd
pd.set_option("display.width", 250)
pd.set_option("display.max_columns", 30)

df = pd.read_parquet("notices.parquet")

print(df["category"].value_counts())
print("\nDefence-directive notices by category:")
print(df.groupby("category")["defence_directive"].agg(["sum", "count"]))

unclear = df[df["category"] == "4_unclear_review_needed"]
print("\nUnclear + defence directive, top buyers:")
print(unclear[unclear["defence_directive"]]["buyer"].value_counts().head(15))
print("\nUnclear, no directive, top buyers:")
print(unclear[~unclear["defence_directive"]]["buyer"].value_counts().head(15))

print("\nTotal value by form type:")
print(df.groupby("form_type")["total_value"].agg(["count", "median"]))