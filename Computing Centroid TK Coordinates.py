import numpy as np
import pandas as pd
import requests
import time

# Load postal data
areas = pd.read_excel("C:/Users/bigat/Desktop/ΔΕΔΔΗΕ/DEDDIE - Density Model Input Data.xlsx", sheet_name="Population per Postal Code -Sal")
areas["postal_code_id"] = areas["Postal Code"].astype(str)
# areas = areas.tail(75).reset_index(drop=True)

# Remove rows where Population is missing or empty
areas["Population"] = (
    pd.to_numeric(
        areas["Population"]
            .astype(str)
            .str.replace(r"[^\d\.]", "", regex=True)
            .replace("", np.nan),
        errors='coerce'
    )
)

areas = areas[~areas["Population"].isna()]

# dropping em from excel to compute em automatically through G-Maps
areas = areas.drop(columns=["Lon", "Lat"])

# Prepare base URL for Nominatim to grab the coorodinates of each postal code (area centroid)
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

# Store results
lats, lons = [], []

for i, row in areas.iterrows():
    postal_code = str(row["postal_code_id"])
    params = {
        "postalcode": postal_code,
        "country": "Greece",
        "format": "json",
        "limit": 1,
        "addressdetails": 0
    }

    try:
        print(f"📮 Looking up: {postal_code}")
        response = requests.get(NOMINATIM_URL, params=params, headers={"User-Agent": "BillyG-TurfGangApp/1.0"})
        data = response.json()

        if data:
            lat = float(data[0]["lat"])
            lon = float(data[0]["lon"])
            lats.append(lat)
            lons.append(lon)
            print(f"✅ {postal_code}: {lat}, {lon}")
        else:
            lats.append(None)
            lons.append(None)
            print(f"❌ {postal_code}: No results")

        time.sleep(1.1)  # Respect the rate limit (1 req/sec)

    except Exception as e:
        print(f"💥 {postal_code}: Error - {e}")
        lats.append(None)
        lons.append(None)

# Add to dataframe
areas["Lat"] = lats
areas["Lon"] = lons

# Save it back
areas.to_csv("C:/Users/bigat/Desktop/ΔΕΔΔΗΕ/areas_with_coords.csv", index=False)
print("📦 Done! Saved as 'areas_with_coords.csv'")
