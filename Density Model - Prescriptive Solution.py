import pandas as pd
import numpy as np
from pulp import *
from geopy.distance import geodesic
import folium
import itertools
import requests
import time
from collections import defaultdict, Counter
import geopandas as gpd
from tqdm import tqdm
from shapely.geometry import Point, mapping
import json


# Load postal data
areas = pd.read_excel("C:/Users/bigat/Desktop/ΔΕΔΔΗΕ/DEDDIE - Density Model Input Data.xlsx", sheet_name="Population per Postal Code -Sal")
areas["postal_code_id"] = areas["Postal Code"].astype(str)

# remove specific areas
# areas = areas[~areas["postal_code_id"].isin([
#     "180 10", "180 11", "180 20", "180 30", "180 40", "180 50",
#     "190 08", "190 15", "801 00", "802 00"
# ])]

# --- CLEAN DATA ---
areas["Population"] = pd.to_numeric(
    areas["Population"]
        .astype(str)
        .str.replace(r"[^\d\.]", "", regex=True)
        .replace("", np.nan),
    errors='coerce'
)
areas = areas[~areas["Population"].isna()]

# --- PARAMETERS ---
min_pop_per_hq = 50000
w_price = 1.0
w_pop = 1.0
hq_penalty = 10000
overlap_penalty = 1000
MAX_REDUNDANCY = 2
# MIN_HQS = 7
# MAX_HQS = 10
MIN_HQS = 2
MAX_HQS = 4
MIN_COVERED_POP = 200_000
MAX_COVERED_POP = 1_730_000
STEP_RADIUS_KM = 0.5
# MAX_RADIUS_KM = 30
MAX_RADIUS_KM = 20

# --- SETUP ---
area_ids = areas["postal_code_id"].tolist()
coords = areas.set_index("postal_code_id")[["Lat", "Lon"]].to_dict("index")
pop_dict = areas.set_index("postal_code_id")["Population"].to_dict()

# --- RENT CLEANUP ---
areas["Average Rent"] = (
    areas["Average Rent"]
    .replace(r"[^\d\.]", "", regex=True)
    .replace("", np.nan)
)
areas["Average Rent"] = pd.to_numeric(areas["Average Rent"], errors='coerce')
areas["price_known"] = ~areas["Average Rent"].isna()
fallback_price = areas["Average Rent"][areas["price_known"]].mean() * 1.5
areas["Average Rent"] = areas["Average Rent"].fillna(fallback_price)
rent_dict = areas.set_index("postal_code_id")["Average Rent"].to_dict()
price_known_dict = areas.set_index("postal_code_id")["price_known"].to_dict()

# --- LOAD POSTAL CODE GEOMETRIES ---
gdf = gpd.read_file("C:/Users/bigat/Desktop/ΔΕΔΔΗΕ/greece-postal-codes.geojson")
gdf["postal_code_id"] = gdf["code"].str.strip()

# --- MERGE GEOMETRIES INTO AREAS ---
areas_geo = areas.merge(gdf[["postal_code_id", "geometry"]], on="postal_code_id", how="left")
areas_geo = gpd.GeoDataFrame(areas_geo, geometry="geometry", crs="EPSG:4326").to_crs(epsg=2100)

# --- BUILD HQ COVERAGE BASED ON BUFFER RADIUS ---
hq_candidates = [j for j in area_ids]
hq_to_covered_areas = {}
hq_radius_map = {}

# --- Spatial Index ---
areas_geo_sindex = areas_geo.sindex

# --- Parameters ---
MAX_AREAS_PER_HQ = 150
MAX_TOTAL_AREAS_PER_HQ = MAX_AREAS_PER_HQ * 3

print("\u2699\ufe0f Starting buffer loop...")
start_time = time.time()

for hq_code in tqdm(hq_candidates):
    buffer_radius = STEP_RADIUS_KM

    while buffer_radius <= MAX_RADIUS_KM:
        hq_geom = Point(coords[hq_code]["Lon"], coords[hq_code]["Lat"])
        hq_geom = gpd.GeoSeries([hq_geom], crs="EPSG:4326").to_crs(epsg=2100)
        buffer = hq_geom.buffer(buffer_radius * 1000).iloc[0]

        possible_matches_idx = list(areas_geo_sindex.intersection(buffer.bounds))
        possible_matches = areas_geo.iloc[possible_matches_idx]

        temp_pop = 0
        temp_ids = set()

        for _, area_row in possible_matches.iterrows():
            geom = area_row["geometry"]
            if geom is None or not geom.is_valid:
                continue

            intersect = buffer.intersection(geom)
            if not intersect.is_empty and geom.area > 0:
                pct = intersect.area / geom.area
                pop = pop_dict[area_row["postal_code_id"]] * pct
                temp_pop += pop
                temp_ids.add(area_row["postal_code_id"])

        if len(temp_ids) > MAX_TOTAL_AREAS_PER_HQ:
            break

        if temp_pop >= MIN_COVERED_POP:
            hq_to_covered_areas[hq_code] = list(temp_ids)
            hq_radius_map[hq_code] = buffer_radius
            break

        buffer_radius += STEP_RADIUS_KM

print(f"✅ Buffer loop completed in {round(time.time() - start_time, 2)} seconds")

lengths = [len(v) for v in hq_to_covered_areas.values()]
print(f"📊 Area coverage size summary:\n{Counter(lengths)}")
print(f"📈 Max areas in one HQ: {max(lengths)}")

print("✂️ Trimming all HQs to max 150 areas each...")
hq_to_covered_areas = {
    j: areas[:MAX_AREAS_PER_HQ]
    for j, areas in hq_to_covered_areas.items()
}

coverage_dict = {
    (i, j): geodesic((coords[i]["Lat"], coords[i]["Lon"]), (coords[j]["Lat"], coords[j]["Lon"])).km
    for j, covered_ids in hq_to_covered_areas.items()
    for i in covered_ids
}

# Include all area-HQ pairs, even if they aren't covered
# coverage_dict = {
#     (i, j): geodesic((coords[i]["Lat"], coords[i]["Lon"]), (coords[j]["Lat"], coords[j]["Lon"])).km
#     for i in area_ids
#     for j in hq_candidates
# }

hq_candidates = list(hq_to_covered_areas.keys())

print(f"✅ {len(hq_candidates)} HQ candidates with valid variable-radius coverage")

must_have_coverage = [
    j for j in area_ids
    if coords[j]["Lat"] < 37.75 and coords[j]["Lon"] > 23.95
]

print(f"🧲 {len(hq_candidates)} HQs can serve ≥ {min_pop_per_hq} people")
print(f"📍 Forcing coverage in {len(must_have_coverage)} SE zones")

x = {j: LpVariable(f"x_{j}", cat=LpBinary) for j in hq_candidates}
y = {(i, j): LpVariable(f"y_{i}_{j}", cat=LpBinary) for (i, j) in coverage_dict}
u = {i: LpVariable(f"u_{i}", cat=LpBinary) for i in area_ids}

for j in hq_candidates:
    pop_sum = sum(pop_dict[i] for i in hq_to_covered_areas[j])
    print(f"{j} can cover ~{int(pop_sum):,} people at radius {hq_radius_map.get(j, 0)} km")

model = LpProblem("Attica_Coverage_Model", LpMinimize)

terms = []

for i in area_ids:
    terms.append(-w_pop * u[i] * pop_dict[i])

for j in hq_candidates:
    rent_val = rent_dict[j]
    price_known = price_known_dict[j]
    penalty_rent = rent_val if price_known else fallback_price * 2.0
    terms.append(w_price * x[j] * penalty_rent)

model += lpSum(terms) + hq_penalty * lpSum(x.values())

model += lpSum(x.values()) >= MIN_HQS
model += lpSum(x.values()) <= MAX_HQS

for j in hq_candidates:
    pop_covered_by_j = lpSum([y[i, j] * pop_dict[i] for i in hq_to_covered_areas[j]])
    model += pop_covered_by_j >= MIN_COVERED_POP * x[j]
    model += pop_covered_by_j <= MAX_COVERED_POP * x[j]

for i in area_ids:
    covered_by = [y[i, j] for (ii, j) in coverage_dict if ii == i and j in hq_candidates]
    if covered_by:
        model += lpSum(covered_by) >= u[i]
        model += lpSum(covered_by) <= 1 #MAX_REDUNDANCY
    else:
        model += u[i] == 0

model += lpSum(u[i] * pop_dict[i] for i in area_ids) >= 0.85 * sum(pop_dict.values())

# --- SOLVE ---
model.solve(PULP_CBC_CMD(msg=True))

# --- RESULTS ---
status = LpStatus[model.status]
print(f"🧠 Optimization status: {status}")

if model.status == LpStatusInfeasible:
    print("❌ INFEASIBLE: Current config can’t reach required coverage.")

selected_hqs = [j for j in hq_candidates if x[j].varValue == 1]
print(f"👑 Selected HQs ({len(selected_hqs)}): {selected_hqs}")



# --- POPULATION PER HQ - CALCULATION THROUGH POLYGONS ---

# 🧊 Freeze original radii for later resets
# original_hq_radius_map = hq_radius_map.copy()

# buffing the coverage of small fries
# boosted_hqs = ["131 22", "176 74"]

# for hq in boosted_hqs:
#     if hq in hq_radius_map:
#         old = hq_radius_map[hq]
#         hq_radius_map[hq] = original_hq_radius_map[hq] + 1.0
#         print(f"📦 {hq} radius reset to original {original_hq_radius_map[hq]} → boosted to {hq_radius_map[hq]}")
#     else:
#         print(f"⚠️ {hq} not in hq_radius_map, skipping")

# hq_radius_map = original_hq_radius_map.copy()
# print("🔁 Radius map reverted to original values.")


# Step 1: Build HQ GeoDataFrame with original CRS
hq_points_df = areas[areas["postal_code_id"].isin(selected_hqs)][["postal_code_id", "Lat", "Lon"]].copy()
hq_points_df["geometry"] = hq_points_df.apply(lambda row: Point(row["Lon"], row["Lat"]), axis=1)

hq_gdf = gpd.GeoDataFrame(hq_points_df, geometry="geometry", crs="EPSG:4326")

# 🧭 Step 2: Reproject to meters BEFORE buffering
hq_gdf = hq_gdf.to_crs(epsg=2100)

# 🧪 Step 3: Now safely buffer in meters
hq_gdf["buffer_geom"] = hq_gdf.apply(
    lambda row: row.geometry.buffer(hq_radius_map.get(row["postal_code_id"], 0) * 1000),
    axis=1
)

# ✅ Step 4: Final GeoDataFrame for intersection use
hq_buffers = gpd.GeoDataFrame(hq_gdf.drop(columns="geometry"), geometry="buffer_geom", crs="EPSG:2100")

# ✅ Sanity check
print("\n📏 Buffer Areas:")
for _, row in hq_buffers.iterrows():
    print(f"{row['postal_code_id']} buffer area: {round(row['buffer_geom'].area, 2)} m²")

for _, hq_row in hq_buffers.iterrows():
    hq_code = hq_row["postal_code_id"]
    buffer = hq_row["buffer_geom"]  # 🔥 Now correctly accessing the buffer polygon

# calculating the population coverage of each location
hq_coverage = defaultdict(float)

# 🔄 Rebuild spatial index
areas_geo = areas_geo.set_geometry("geometry").to_crs(epsg=2100)
areas_geo = areas_geo[~areas_geo["geometry"].is_empty & areas_geo["geometry"].is_valid]
areas_geo_sindex = areas_geo.sindex

# 🔁 Calculate covered population
for _, hq_row in hq_buffers.iterrows():
    hq_code = hq_row["postal_code_id"]
    buffer = hq_row["buffer_geom"]

    # Find nearby postal zones
    possible_matches_idx = list(areas_geo_sindex.intersection(buffer.bounds))
    possible_matches = areas_geo.iloc[possible_matches_idx]

    for _, area_row in possible_matches.iterrows():
        pop = area_row["Population"]
        geom = area_row["geometry"]

        if geom is None or not geom.is_valid or geom.is_empty:
            continue

        intersect = buffer.intersection(geom)
        if not intersect.is_empty and geom.area > 0:
            pct_covered = intersect.area / geom.area
            hq_coverage[hq_code] += pop * pct_covered

# prepare a final dataframe with all relevant info
selected_hq_df = areas[areas["postal_code_id"].isin(selected_hqs)].copy()

# 🔗 Add covered population
selected_hq_df["Covered Population"] = selected_hq_df["postal_code_id"].map(hq_coverage).fillna(0).astype(int)

# 📏 Add buffer radius in km
selected_hq_df["Buffer Radius (km)"] = selected_hq_df["postal_code_id"].map(hq_radius_map).fillna(0)

# ✅ Add buffer geometry (optional for mapping/export)
selected_hq_df = selected_hq_df.merge(
    hq_buffers[["postal_code_id", "buffer_geom"]], on="postal_code_id", how="left"
)

# 🧙 Convert to GeoDataFrame for export/mapping
selected_hq_gdf = gpd.GeoDataFrame(selected_hq_df, geometry="buffer_geom", crs="EPSG:2100")
selected_hq_gdf

# export to excel
selected_hq_df.to_excel("C:/Users/bigat/Desktop/ΔΕΔΔΗΕ/Final_Proposed_Stores_TK.xlsx", index=False)




# --- PREPARING AN ACCURATE MAP WITH VARIABLE BUFFERS ---

center_lat = areas["Lat"].mean()
center_lon = areas["Lon"].mean()
m = folium.Map(location=[center_lat, center_lon], zoom_start=11)

# Drop duplicate HQs (just in case)
selected_hq_gdf = selected_hq_gdf.drop_duplicates(subset=["postal_code_id"])

# Reproject buffer geometries back to EPSG:4326 (so Folium can understand it)
hq_buffers_wgs84 = hq_buffers.to_crs(epsg=4326)

# Add each buffer polygon with color and popup
for _, row in hq_buffers_wgs84.iterrows():
    lat, lon = row["Lat"], row["Lon"]
    buffer_geojson = json.loads(gpd.GeoSeries([row["buffer_geom"]]).to_json())["features"][0]["geometry"]

    folium.GeoJson(
        buffer_geojson,
        style_function=lambda x: {
            "fillColor": "red",
            "color": "red",
            "weight": 2,
            "fillOpacity": 0.3,
        },
        tooltip=f"HQ {row['postal_code_id']}<br>CovPop: {int(hq_coverage.get(row['postal_code_id'], 0))}"
    ).add_to(m)

    folium.Marker(
        location=(lat, lon),
        icon=folium.Icon(color='red', icon='home'),
        popup=f"HQ {row['postal_code_id']}"
    ).add_to(m)

# Save and export
m.save("C:/Users/bigat/Desktop/ΔΕΔΔΗΕ/hq_coverage_map.html")
print("✅ Clean dynamic-buffer map saved to 'hq_coverage_map.html'")