import pandas as pd
pd.set_option("display.width", 250)
pd.set_option("display.max_columns", 30)
pd.set_option("display.max_colwidth", 60)

df = pd.read_parquet("notices.parquet")
print(df["rules_version"].iloc[0], "|", len(df), "notices")
print(df["category"].value_counts())

u = df[df["category"] == "5_unclear_review_needed"]
print("\nTop 25 buyers still unclear:")
print(u["buyer"].value_counts().head(25))

d = df[df["category"] == "2_defence_buyer_other"]
print("\n25 random buyers in category 2 (look for false positives):")
print(d["buyer"].drop_duplicates().sample(25, random_state=1))