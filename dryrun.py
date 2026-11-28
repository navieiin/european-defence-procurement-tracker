import pandas as pd

df = pd.read_csv("procurement_notices.csv")
print("Rows:", len(df))
print("Unique publication numbers:", df["publication_number"].nunique())
print("Duplicates:", len(df) - df["publication_number"].nunique())
print(df["publication_date"].str[:7].value_counts().sort_index())