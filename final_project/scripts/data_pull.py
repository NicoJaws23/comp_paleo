import numpy as np
import pandas as pd
from sqlalchemy import create_engine
from config import BEHAVIOR_DSN, GPS_DSN

beh = create_engine(BEHAVIOR_DSN)
gps = create_engine(GPS_DSN)
TOL_SEC = 60                        # max gap between a focal data record and its GPS fix

# Behavioral database: observer sample -> avistaje -> focal sample -> focal data
query = """
    SELECT os.Obs_Sample_ID, os.Observer, os.Date,
           a.Avistaje_ID, a.Taxon, a."Group" AS grp,
           fs.Focal_Sample_ID, fs.Focal_Animal,
           d.Focal_Data_ID, d.Time, d.Behavior, d.Exclude_GPS_Location_Data AS excl
    FROM observer_samples os
    JOIN avistajes a       ON a.Obs_Sample_ID = os.Obs_Sample_ID
    JOIN focal_samples fs  ON fs.Avistaje_ID = a.Avistaje_ID
    JOIN focal_data_atelines d ON d.Focal_Sample_ID = fs.Focal_Sample_ID
"""
df = pd.read_sql(query, beh)

# Geospatial database: GPS fixes
fixes = pd.read_sql("SELECT obs_sample_id, gps_used, local_date, local_time, latitude, longitude FROM gps_points", gps)
fixes["gps_used"] = fixes["gps_used"].fillna("?")
# some samples have two GPS units running at once: keep the unit with more fixes
best = (fixes.groupby(["obs_sample_id", "gps_used"]).size().rename("n").reset_index()
             .sort_values("n").drop_duplicates("obs_sample_id", keep="last"))
fixes = fixes.merge(best[["obs_sample_id", "gps_used"]])

# attach the nearest GPS fix (same OS number and date, within TOL_SEC) to each focal data row
df["sec"] = pd.to_timedelta(df["Time"], errors="coerce").dt.total_seconds()
fixes["sec"] = pd.to_timedelta(fixes["local_time"], errors="coerce").dt.total_seconds()
ok = df["sec"].notna()
located = pd.merge_asof(df[ok].sort_values("sec"),
                        fixes.dropna(subset=["sec"]).sort_values("sec")[["obs_sample_id", "local_date", "sec", "latitude", "longitude"]],
                        on="sec", left_by=["Obs_Sample_ID", "Date"], right_by=["obs_sample_id", "local_date"],
                        tolerance=TOL_SEC, direction="nearest")
df = (pd.concat([located, df[~ok]]).drop(columns=["sec", "obs_sample_id", "local_date"])
        .sort_values(["Focal_Sample_ID", "Focal_Data_ID"]).reset_index(drop=True))

# GPS track: every fix inside each Lagothrix avistaje's time window (used for the 95% KDE home ranges)
av = pd.read_sql("""
    SELECT a.Avistaje_ID, a.Obs_Sample_ID, a."Group" AS grp, a.Time_Enc, a.Time_Left_Lost, os.Date
    FROM avistajes a JOIN observer_samples os ON os.Obs_Sample_ID = a.Obs_Sample_ID
    WHERE a."Group" LIKE 'Lagothrix%'
""", beh)
track = av.merge(fixes[["obs_sample_id", "local_date", "local_time", "latitude", "longitude"]],
                 left_on=["Obs_Sample_ID", "Date"], right_on=["obs_sample_id", "local_date"])
track = track[(track["local_time"] >= track["Time_Enc"]) & (track["local_time"] <= track["Time_Left_Lost"])]
track = track.drop(columns="obs_sample_id").reset_index(drop=True)

print(query)
print(df.head().to_string(), "\n")
print(f"{len(df)} focal data rows, {df['latitude'].notna().sum()} with a GPS fix; {len(track)} GPS fixes in Lagothrix avistajes")
