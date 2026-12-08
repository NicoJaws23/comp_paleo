import base64
import os
import html as _html
import json
import struct
import zlib

import numpy as np
import pandas as pd
from scipy.ndimage import gaussian_filter
from plotnine import *
import statsmodels.formula.api as smf
from IPython.display import HTML, display
import html as _html
frame = lambda doc, h: HTML(f'<iframe srcdoc="{_html.escape(doc, quote=True)}" '
                            f'style="width:100%;height:{h}px;border:1px solid #ccc;border-radius:6px"></iframe>')

# ---- Settings ---------------------------------------------------------------
GROUPS       = ["Lagothrix C", "Lagothrix D", "Lagothrix G", "Lagothrix P"]
GROUP_COLORS = ["#00bcd4", "#ffeb3b", "#ff4081", "#76ff03"]          # map outline colours
LINE_COLORS  = ["#0097a7", "#f9a825", "#d81b60", "#558b2f"]          # same hues, darker, for the line graph
MIN_MONTH_DAYS = 3                       # a month needs >= this many follow days to get a home range
ETHOGRAM_CSV = "ethogram_codes.csv"      # code -> general category (edit to reclassify)
CATEGORIES   = ["Rest", "Forage", "Move", "Social", "Other", "Out of view"]   # map layers and spatial test
VIRIDIS      = ["#440154", "#482878", "#3e4989", "#31688e", "#26828e",
                "#1f9e89", "#35b779", "#6ece58", "#b5de2b", "#fde725"]   # low use -> high use
UD_LEVEL    = 0.95                      # home range = smallest area holding 95% of use
CELL_M       = 25                        # grid cell size, metres
MIN_POINTS   = 30                        # skip a behaviour layer with fewer located records
GPS_STRIDE   = 2                         # plot every Nth GPS fix (keeps the file small)
SPREAD_CELL_M     = 50                  # cell size for the behaviour-share surface, metres
SPREAD_MIN_CELL_N = 15                   # cells with fewer records are ignored (their shares are noise)
SPREAD_PERMS      = 1000                  # permutations for the significance star

# activity budget (all groups combined)
BUDGET_GROUP_PREFIX = "Lagothrix"        # every group whose name starts with this
BUDGET_CATEGORIES   = ["Rest", "Forage", "Move", "Social", "Other"]
BUDGET_COLORS       = {"Rest": "#3b82f6", "Forage": "#16a34a", "Move": "#f59e0b",
                       "Social": "#ef4444", "Other": "#6b7280"}
BUDGET_STATES_ONLY  = True               # True: only instantaneous states; False: also count events (X-, B-, E-)

# environment (2005-2016 field-site records: minimum temperature, 24 h rainfall, fruit abundance)
ENV_CSV            = "pone.0210494.s001.csv"
ENV_COLORS         = {"Average Rainfall": "#0369a1", "Average Minimum Temperature": "#b91c1c", "Average Fruit Abundance": "#6d28d9"}   # darker than the bars
ANGLE_X            = theme(axis_text_x=element_text(angle=45, ha="right"))   # slanted month labels
MIN_GROUP_MONTH_RECORDS = 50             # a group-month needs this many state records to enter the behaviour models

# 1. GPS track for each group (from the data-pull chunk: fixes inside each avistaje's time window)
hr = track[track["grp"].isin(GROUPS)]
pts = hr

# projection: local metres around the study area (fine at this scale) ----
lat0, lon0 = pts["latitude"].mean(), pts["longitude"].mean()
phi = np.radians(lat0)
M_LAT = 111132.92 - 559.82 * np.cos(2 * phi) + 1.175 * np.cos(4 * phi)   # metres per degree
M_LON = 111412.84 * np.cos(phi) - 93.5 * np.cos(3 * phi) + 0.118 * np.cos(5 * phi)
to_xy = lambda lon, lat: ((np.asarray(lon) - lon0) * M_LON, (np.asarray(lat) - lat0) * M_LAT)
to_ll = lambda x, y: (round(lat0 + y / M_LAT, 5), round(lon0 + x / M_LON, 5))

# 2. Behaviour records: Converting behavior codes (RVA, FENL, MWI, etc.) to general categories (Rest, Forage, Move, Social, Other, Out of view)
fd = df[df["grp"].isin(GROUPS) & df["Behavior"].notna()]

eth = pd.read_csv(ETHOGRAM_CSV).set_index("code")["category"]

def to_categories(df):
    """One row per behaviour code: 'RVA/X-AT+/' -> RVA (a state) and AT+ (an event, X- prefix).
    Adds code, is_event and category; codes that are not in the ethogram are dropped."""
    df = df.assign(code=df["Behavior"].str.split("/")).explode("code")
    code = (df["code"].fillna("").str.upper().str.replace(r"\(.*?\)", "", regex=True)
            .str.strip().str.split().str[0])
    df["is_event"] = code.fillna("").str.match(r"^[BEX]-")
    df["code"] = code.str.replace(r"^[BEX]-", "", regex=True)
    df = df.dropna(subset=["code"])
    df["category"] = df["code"].map(eth)
    return df.dropna(subset=["category"])

fd = to_categories(fd)
fd = fd[fd["category"].isin(CATEGORIES)]                 # spatial analyses
loc = fd[(fd["excl"].fillna(0) == 0) & fd["latitude"].notna()]   # located records
loc = loc.assign(sec=pd.to_timedelta(loc["Time"], errors="coerce").dt.total_seconds()).dropna(subset=["sec"])

# 3. Kernel density estimation (KDE) for home ranges and behavioural utilisation distributions
def kde(x, y, grid, h=None):
    """Gaussian KDE on the grid. Default bandwidth = reference bandwidth (sigma * n^(-1/6));
    pass h to use a fixed bandwidth so different samples are smoothed identically."""
    if h is None:
        h = max(0.5 * (x.std() + y.std()) * len(x) ** (-1 / 6), CELL_M)
    return smooth(hist2d(x, y, grid), h), h

def hist2d(x, y, grid):
    """Counts of points per grid cell."""
    return np.histogram2d(x, y, bins=[grid["nx"], grid["ny"]],
                          range=[[grid["x0"], grid["x0"] + grid["nx"] * CELL_M],
                                 [grid["y0"], grid["y0"] + grid["ny"] * CELL_M]])[0]

def smooth(H, h):
    """Gaussian smoothing of a grid of counts with bandwidth h metres; returns a density that sums to 1."""
    Z = gaussian_filter(H, sigma=h / CELL_M, truncate=4, mode="constant")
    return Z / Z.sum()

def contour_level(Z, p):
    """Density value whose upper set holds proportion p of the total use."""
    z = np.sort(Z.ravel())[::-1]
    return z[np.searchsorted(np.cumsum(z), p)]

# marching squares: corner bits a(bl)=1 b(br)=2 c(tr)=4 d(tl)=8; edges B,R,T,L
_CASES = {1: "LB", 2: "BR", 3: "LR", 4: "RT", 5: "LB RT", 6: "BT", 7: "LT", 8: "LT",
          9: "BT", 10: "BR LT", 11: "RT", 12: "LR", 13: "BR", 14: "LB"}

# Homerange outline based on all Avistaje points for a group
def outline(Z, thr, grid):
    def cross(i1, j1, v1, i2, j2, v2):
        t = (thr - v1) / (v2 - v1)
        i, j = i1 + (i2 - i1) * t, j1 + (j2 - j1) * t
        return list(to_ll(grid["x0"] + (i + .5) * CELL_M, grid["y0"] + (j + .5) * CELL_M))
    segs, Zl = [], Z.tolist()
    for i in range(grid["nx"] - 1):
        for j in range(grid["ny"] - 1):
            a, b, c, d = Zl[i][j], Zl[i + 1][j], Zl[i + 1][j + 1], Zl[i][j + 1]
            idx = (a >= thr) + 2 * (b >= thr) + 4 * (c >= thr) + 8 * (d >= thr)
            if idx in (0, 15):
                continue
            edge = {"B": lambda: cross(i, j, a, i + 1, j, b), "R": lambda: cross(i + 1, j, b, i + 1, j + 1, c),
                    "T": lambda: cross(i, j + 1, d, i + 1, j + 1, c), "L": lambda: cross(i, j, a, i, j + 1, d)}
            for pair in _CASES[idx].split():
                segs.append([edge[pair[0]](), edge[pair[1]]()])
    return segs

_STOPS = np.array([[int(c[i:i + 2], 16) for i in (1, 3, 5)] for c in VIRIDIS], dtype=float)

# Heat-map of KDE
def heat_png(rel):
    img = rel.T[::-1]
    t = np.nan_to_num(img)
    pos = t * (len(_STOPS) - 1)
    lo = np.clip(pos.astype(int), 0, len(_STOPS) - 2)
    f = (pos - lo)[..., None]
    out = np.zeros(img.shape + (4,), dtype=np.uint8)
    out[..., :3] = (_STOPS[lo] * (1 - f) + _STOPS[lo + 1] * f).astype(np.uint8)
    out[..., 3] = np.where(np.isnan(img) | (img < 0.03), 0, 255 * (0.35 + 0.55 * t ** 0.7)).astype(np.uint8)
    h, w = img.shape
    raw = b"".join(b"\x00" + out[r].tobytes() for r in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()

monthly, map_groups = [], []
for g, color in zip(GROUPS, GROUP_COLORS):
    pg = hr[hr["grp"] == g]
    if len(pg) < MIN_POINTS:
        print(f"{g}: only {len(pg)} GPS points, skipped")
        continue
    x, y = to_xy(pg["longitude"], pg["latitude"])
    pad = 600
    grid = dict(x0=x.min() - pad, y0=y.min() - pad,
                nx=int(np.ceil((x.max() - x.min() + 2 * pad) / CELL_M)),
                ny=int(np.ceil((y.max() - y.min() + 2 * pad) / CELL_M)))
    Z, h = kde(x, y, grid)
    thr = contour_level(Z, UD_LEVEL)
    area = (Z >= thr).sum() * CELL_M ** 2 / 1e6

    # month-by-month home range: same method and grid, using only that month's fixes
    for month, pm in pg.groupby(pg["local_date"].str[:7]):
        days = pm["local_date"].nunique()
        if days < MIN_MONTH_DAYS:
            continue
        mx, my = to_xy(pm["longitude"], pm["latitude"])
        Zm, _ = kde(mx, my, grid)
        monthly.append(dict(group=g, month=month, days=days, fixes=len(pm),
                            area=(Zm >= contour_level(Zm, UD_LEVEL)).sum() * CELL_M ** 2 / 1e6))

    south, west = to_ll(grid["x0"], grid["y0"])
    north, east = to_ll(grid["x0"] + grid["nx"] * CELL_M, grid["y0"] + grid["ny"] * CELL_M)
    overall = heat_png(np.where(Z >= thr, Z / Z.max(), np.nan))   # all GPS points, shown only inside the 95% range
    # behaviour layers: how common the behaviour is at each spot compared with its share over the whole range
    #   relative use = smoothed count of the behaviour's records / smoothed count of all located records
    #   1 = as common as in the range overall, 2 = twice as common, 0 = absent
    la = loc[loc["grp"] == g]
    ax, ay = to_xy(la["longitude"], la["latitude"])
    Za, _ = kde(ax, ay, grid, h=h)
    inside = Za >= contour_level(Za, UD_LEVEL)               # only where there are enough records for a stable ratio
    heat = {}
    for c in CATEGORIES:
        pc = la[la["category"] == c]
        if len(pc) < MIN_POINTS:
            continue
        bx, by = to_xy(pc["longitude"], pc["latitude"])
        Zb, _ = kde(bx, by, grid, h=h)
        rel = np.where(inside, Zb / np.maximum(Za, 1e-12), np.nan)
        heat[c] = dict(png=heat_png(np.clip(rel, 0, 2) / 2), n=len(pc))     # colour scale: 0 .. 1 (average) .. 2+
    map_groups.append(dict(
        name=g, color=color, area=round(area, 3), fixes=len(pg), bounds=[[south, west], [north, east]],
        outline=outline(Z, thr, grid), heat=heat, overall=overall,
        pts=[[round(a, 5), round(b, 5)] for a, b in zip(pg["latitude"][::GPS_STRIDE], pg["longitude"][::GPS_STRIDE])]))

# 4. ggplot graphs
# 4a. Monthly home range size per group
home_plot = None
if monthly:
    mdf = pd.DataFrame(monthly)
    present = [g for g in GROUPS if g in set(mdf["group"])]
    mdf["group"] = pd.Categorical(mdf["group"], present)
    mdf["month"] = pd.to_datetime(mdf["month"] + "-01")
    home_plot = (
        ggplot(mdf, aes("month", "area", color="group", group="group"))
        + geom_line()
        + geom_point(aes(size="days"))
        + scale_color_manual(values=[c for g, c in zip(GROUPS, LINE_COLORS) if g in present])
        + scale_x_datetime(date_breaks="1 month", date_labels="%b %Y")
        + labs(x="", y="95% KDE home range (km\u00b2)", color="Group", size="Follow days",
               title="Monthly home range size")
        + theme_bw() + theme(figure_size=(10, 4.5)) + ANGLE_X)

# Monthly rain, temperature, and fruit availability.
env = env_show = None
if os.path.exists(ENV_CSV):
    raw = pd.read_csv(ENV_CSV, encoding="latin-1", na_values=["NA"])
    raw.columns = ["date", "taxon", "group", "sex", "status", "activity", "hrs", "temp", "rain", "fruit"]
    raw["date"] = pd.to_datetime(raw["date"], format="%d-%b-%y", errors="coerce")
    daily = raw.dropna(subset=["date"]).groupby("date")[["temp", "rain", "fruit"]].mean()
    by_ym = daily.groupby([daily.index.year, daily.index.month]).mean()
    env = by_ym.groupby(level=1).mean()
    env.index.name = "cal"
    env_show = pd.DataFrame({
        "month": [pd.Timestamp(2000, m, 1).strftime("%b") for m in env.index],
        "Average Rainfall (mm/day)": env["rain"].round(1).to_numpy(), "Average Min temperature (\u00b0C)": env["temp"].round(1).to_numpy(),
        "Average Fruit Abundance": env["fruit"].round(2).to_numpy(),
        "Years": by_ym.dropna(how="all").groupby(level=1).size().reindex(env.index).to_numpy(),
        "Sampled days": daily.groupby(daily.index.month).size().reindex(env.index).to_numpy()})
else:
    print(f"{ENV_CSV} not found: skipping rainfall, temperature and fruit abundance")

# 4b. Monthly activity budget
bf = df[df["grp"].str.startswith(BUDGET_GROUP_PREFIX, na=False) & df["Behavior"].notna() & df["Date"].notna()]
bf = to_categories(bf)
if BUDGET_STATES_ONLY:
    bf = bf[~bf["is_event"]] 
bf = bf[bf["category"].isin(BUDGET_CATEGORIES)].assign(month=lambda d: d["Date"].str[:7])
counts = (bf.groupby(["month", "category"]).size().unstack(fill_value=0)
            .reindex(columns=BUDGET_CATEGORIES, fill_value=0))

budget_plot = None
if len(counts):
    months = pd.period_range(counts.index.min(), counts.index.max(), freq="M").strftime("%Y-%m")
    counts = counts.reindex(months, fill_value=0).rename_axis("month")
    total = counts.sum(axis=1)
    prop = counts.div(total.where(total > 0), axis=0).fillna(0)
    labels = [pd.to_datetime(m + "-01").strftime("%b %Y") for m in months]
    lab = dict(zip(months, labels))
    budget = prop.reset_index().melt(id_vars="month", var_name="category", value_name="prop")
    budget["month"] = pd.Categorical(budget["month"].map(lab), labels, ordered=True)
    budget["category"] = pd.Categorical(budget["category"], BUDGET_CATEGORIES)
    totals = pd.DataFrame({"month": pd.Categorical([lab[m] for m in total.index], labels, ordered=True),
                           "y": 1.04, "label": [f"n={n:,}" if n else "" for n in total]})
    ymax = max(float(prop.to_numpy().max()), 0.05) * 1.18
    totals["y"] = ymax * 0.97
    budget_plot = (
        ggplot(budget, aes("month", "prop", fill="category"))
        + geom_col(position="dodge", alpha=0.5)
        + scale_fill_manual(values=[BUDGET_COLORS[c] for c in BUDGET_CATEGORIES])
        + scale_y_continuous(labels=lambda b: [f"{v:.0%}" for v in b], limits=(0, ymax))
        + labs(x="", y="Share of focal records", fill="Behaviour",
               title="Monthly activity budget, all " + BUDGET_GROUP_PREFIX + " groups")
        + theme_bw() + theme(figure_size=(10, 5)) + ANGLE_X)
    if env is not None:
        cal = [int(m[5:]) for m in months]
        lines = []
        for name, col in zip(ENV_COLORS, ["rain", "temp", "fruit"]):
            v = env[col].reindex(cal).to_numpy(float)
            if np.isfinite(v).any() and np.nanmax(v) > np.nanmin(v):
                v = (v - np.nanmin(v)) / (np.nanmax(v) - np.nanmin(v)) * ymax * 0.85
                lines.append(pd.DataFrame({"month": pd.Categorical(labels, labels, ordered=True), "y": v, "variable": name}))
        if lines:
            lines = pd.concat(lines)
            lines["variable"] = pd.Categorical(lines["variable"], list(ENV_COLORS))
            key = "Environment\n(rescaled: lowest month at 0,\nhighest near top of bars)"
            budget_plot = (budget_plot
                           + geom_line(aes("month", "y", color="variable", linetype="variable", group="variable"),
                                       data=lines, inherit_aes=False, size=1.6)
                           + geom_point(aes("month", "y", color="variable", shape="variable"),
                                        data=lines, inherit_aes=False, size=3.5, fill="white", stroke=1.2)
                           + scale_color_manual(values=ENV_COLORS)
                           + scale_linetype_manual(values=["solid", "dashed", "dotted"])
                           + scale_shape_manual(values=["o", "s", "^"])
                           + labs(color=key, linetype=key, shape=key,
                                  subtitle="bars: share of focal records (n = records); lines: typical 2005-2016 value for that calendar month"))

# 5. Statistics
# 5a. Is a behaviour spread evenly over the home range or concentrated in parts of it?
#   Spread = standard deviation, across 50 m cells, of the share of records that are the behaviour.
#   Concentration index = observed spread / spread expected by chance. 1 = as even as chance, > 1 = concentrated.
#   Chance is built by shifting each focal sample's behaviour sequence circularly in time: that keeps bouts and each
#   sample's behaviour mix but slides them to other places along the same path. * = still significant after a
#   Holm correction across the whole table.
def holm(p):
    """Holm-adjusted p-values."""
    p = np.asarray(p, float)
    o = np.argsort(p)
    adj = np.minimum(1, np.maximum.accumulate((len(p) - np.arange(len(p))) * p[o]))
    out = np.empty(len(p))
    out[o] = adj
    return out

def spread_test(x, y, sample, time, flag, cell_m=SPREAD_CELL_M, min_n=SPREAD_MIN_CELL_N, n_perm=SPREAD_PERMS, seed=1):
    """x, y in metres; sample = focal sample ID; time = seconds; flag = 1 if the record is the behaviour.
    Returns observed spread, expected spread under the null, and a one-sided p-value (more spread than expected)."""
    cx = np.floor((x - x.min()) / cell_m).astype(int)
    cy = np.floor((y - y.min()) / cell_m).astype(int)
    uniq, cell = np.unique(cx * 100000 + cy, return_inverse=True)
    ids = np.flatnonzero(np.bincount(cell) >= min_n)
    if len(ids) < 10:
        return None
    pos = -np.ones(len(uniq), int)
    pos[ids] = np.arange(len(ids))
    samp = pd.factorize(np.asarray(sample))[0]
    o = np.lexsort((np.asarray(time), samp))                # records in time order within each focal sample
    rec_all, flag, samp = pos[cell][o], np.asarray(flag)[o].astype(float), samp[o]
    if flag.sum() == 0 or flag.sum() == len(flag):
        return None
    start = np.r_[0, np.flatnonzero(np.diff(samp)) + 1]     # first record of each sample
    length = np.diff(np.r_[start, len(samp)])
    block = np.repeat(np.arange(len(start)), length)
    offset = np.arange(len(samp)) - start[block]
    valid = rec_all >= 0                                    # records that fall in a usable cell
    rec = rec_all[valid]
    nk = np.bincount(rec, minlength=len(ids))
    stat = lambda f: (np.bincount(rec, weights=f[valid], minlength=len(ids)) / nk).std()
    obs = stat(flag)
    rng = np.random.default_rng(seed)
    perm = np.empty(n_perm)
    for i in range(n_perm):
        shift = (rng.random(len(start)) * length).astype(int)           # random circular shift per sample
        perm[i] = stat(flag[start[block] + (offset - shift[block]) % length[block]])
    return dict(observed=obs, expected=perm.mean(), p=(1 + np.sum(perm >= obs)) / (n_perm + 1))

spread = {}
for g in GROUPS:
    pg = loc[loc["grp"] == g]
    if len(pg) < MIN_POINTS:
        continue
    gx, gy = to_xy(pg["longitude"], pg["latitude"])
    for c in CATEGORIES:
        flag = (pg["category"] == c).to_numpy()
        if flag.sum() >= MIN_POINTS:
            res = spread_test(gx, gy, pg["Focal_Sample_ID"].to_numpy(), pg["sec"].to_numpy(), flag)
            if res:
                spread[(c, g)] = res
spread_show = None
if spread:                                                   # behaviours as rows, one column per group
    keys = list(spread)
    p_holm = dict(zip(keys, holm([spread[k]["p"] for k in keys])))
    cells = {k: f"{spread[k]['observed'] / spread[k]['expected']:.2f}" + (" *" if p_holm[k] < 0.05 else "") for k in keys}
    spread_show = (pd.Series(cells).unstack().reindex(index=CATEGORIES, columns=GROUPS)
                     .dropna(how="all").fillna("").rename_axis("Behaviour").reset_index())

# 5b. Activity budget vs environment: one linear mixed model per behavioural category,
#   share ~ rainfall + temperature + fruit abundance + (1 | group)
#   share = % of a group's state records in the month that are the category (one row per group x month).
#   Predictors are standardised, so each coefficient is the change in percentage points per 1 SD.
LABELS = {"Intercept": "Intercept", "rain": "Rainfall", "temp": "Minimum temperature", "fruit": "Fruit abundance"}
HEADERS = ["Activity", "Variable", "Coefficient \u00b1 SE", "z value", "P value", "Marginal R\u00b2", "Conditional R\u00b2"]
env_fx = None  
if env is not None:
    gm = (bf.groupby(["grp", "month", "category"]).size().unstack(fill_value=0)
            .reindex(columns=BUDGET_CATEGORIES, fill_value=0))
    gm["total"] = gm.sum(axis=1)
    gm = gm[gm["total"] >= MIN_GROUP_MONTH_RECORDS].reset_index()
    gm["cal"] = gm["month"].str[5:].astype(int)
    gm = gm.join(env[["rain", "temp", "fruit"]], on="cal").dropna(subset=["rain", "temp", "fruit"])
    gm[["rain", "temp", "fruit"]] = (gm[["rain", "temp", "fruit"]] - gm[["rain", "temp", "fruit"]].mean()) / gm[["rain", "temp", "fruit"]].std()
    body = []
    if len(gm) >= 12 and gm["grp"].nunique() >= 2 and gm["month"].nunique() >= 6:
        for c in BUDGET_CATEGORIES:
            gm["share"] = 100 * gm[c] / gm["total"]
            fit = None
            for kw in ({}, {"method": ["powell"]}):         # if the default optimiser hits a singular matrix, try another
                try:
                    fit = smf.mixedlm("share ~ rain + temp + fruit", gm, groups=gm["grp"]).fit(**kw)
                    break
                except Exception:
                    pass
            if fit is None:
                print(f"{c}: the model could not be fit")
                continue
            var_f = np.var(fit.model.exog @ np.asarray(fit.fe_params))        # variance explained by the fixed effects
            var_g, var_e = float(fit.cov_re.iloc[0, 0]), fit.scale             # between-group and residual variance
            r2_marginal = var_f / (var_f + var_g + var_e)                       # fixed effects only
            r2_conditional = (var_f + var_g) / (var_f + var_g + var_e)          # fixed effects + group baselines
            span = f'rowspan="{len(LABELS)}" style="vertical-align:middle"'     # cells shared by all rows of an activity
            for i, (term, label) in enumerate(LABELS.items()):
                p = fit.pvalues[term]
                cells = [label, f"{fit.params[term]:.2f} \u00b1 {fit.bse[term]:.2f}",
                         f"{fit.params[term] / fit.bse[term]:.2f}", "< 0.001" if p < 0.001 else f"{p:.3f}"]
                first = i == 0
                body.append(f'<tr style="border-top:2px solid #999">' if first else "<tr>")
                body.append(f"<td {span}><b>{c}</b></td>" if first else "")
                body.append("".join(f"<td>{x}</td>" for x in cells))
                body.append(f"<td {span}>{r2_marginal:.2f}</td><td {span}>{r2_conditional:.2f}</td>" if first else "")
                body.append("</tr>")
    if body:
        env_fx = ('<table class="table"><thead><tr>' + "".join(f"<th>{h}</th>" for h in HEADERS)
                  + "</tr></thead><tbody>" + "".join(body) + "</tbody></table>")

hr_summary = None
if monthly:                                                   # simple summary of the monthly areas, km2
    hr_summary = (pd.DataFrame(monthly).groupby("group")["area"].agg(months="size", mean="mean", min="min", max="max")
                    .round(2).reset_index())

# 6. Leaflet map
PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Lagothrix home ranges</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.css">
<style>
html,body{margin:0;height:100%}#map{height:100%}
.panel{background:rgba(255,255,255,.96);padding:8px 10px;border-radius:6px;box-shadow:0 1px 6px rgba(0,0,0,.35);
  font:12px/1.55 system-ui,sans-serif;color:#222;max-width:240px}
.panel h4{margin:8px 0 2px;font-size:12px}.panel h4:first-child{margin-top:0}
.panel label{display:flex;align-items:center;gap:6px;cursor:pointer;white-space:nowrap}
.sw{display:inline-block;width:14px;height:14px;border-radius:3px;border:1px solid #0007}
.panel .note{color:#555;font-size:11px;margin-top:6px;white-space:normal}
.bar{height:10px;border-radius:3px;border:1px solid #0004}
.scale{display:flex;justify-content:space-between;font-size:10px;color:#555}
.panel a{cursor:pointer;color:#06c;margin-right:8px;font-size:11px}
</style></head><body><div id="map"></div>
<script src="https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.js"></script>
<script>
const DATA = __DATA__;
const el = (tag, props = {}, kids = []) => {
  const e = document.createElement(tag); Object.assign(e, props);
  kids.forEach(k => e.appendChild(typeof k === 'string' ? document.createTextNode(k) : k)); return e;
};
const map = L.map('map', {preferCanvas: true});
const street = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}',
  {maxZoom: 19, attribution: 'Tiles &copy; Esri'}).addTo(map);
const sat = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
  {maxZoom: 19, attribution: 'Tiles &copy; Esri'});
L.control.layers({'Street (Esri)': street, 'Satellite (Esri)': sat},
                 null, {position: 'topleft'}).addTo(map);
map.createPane('gps').style.zIndex = 420;
map.createPane('outline').style.zIndex = 450;

const state = {groups: {}, cats: {}, gps: false, all: false, opacity: 0.85};
const cats = DATA.categories.filter(c => DATA.groups.some(g => g.heat[c.name]));
cats.forEach((c, i) => state.cats[c.name] = i === 0);              // first category on by default
const bounds = [];
DATA.groups.forEach(g => {
  state.groups[g.name] = true;
  g.layers = {
    casing: L.polyline(g.outline, {color: '#000', weight: 5, interactive: false, pane: 'outline'}),
    line: L.polyline(g.outline, {color: g.color, weight: 2.5, interactive: false, pane: 'outline'}),
    gps: L.layerGroup(g.pts.map(p => L.circleMarker(p, {radius: 1.5, weight: 0, fillColor: g.color,
      fillOpacity: 0.7, interactive: false, pane: 'gps'}))),
    all: L.imageOverlay(g.overall, g.bounds, {opacity: state.opacity, interactive: false}),
    heat: {}
  };
  cats.forEach(c => { if (g.heat[c.name]) g.layers.heat[c.name] =
    L.imageOverlay(g.heat[c.name].png, g.bounds, {opacity: state.opacity, interactive: false}); });
  bounds.push(g.bounds[0], g.bounds[1]);
});
const toggle = (layer, on) => {
  if (on && !map.hasLayer(layer)) layer.addTo(map);
  else if (!on && map.hasLayer(layer)) map.removeLayer(layer);
};
function refresh() {
  DATA.groups.forEach(g => {
    const on = state.groups[g.name];
    toggle(g.layers.casing, on); toggle(g.layers.line, on); toggle(g.layers.gps, on && state.gps);
    toggle(g.layers.all, on && state.all);
    Object.keys(g.layers.heat).forEach(c => toggle(g.layers.heat[c], on && state.cats[c]));
  });
}
const boxes = {groups: [], cats: []};
function checkRow(kind, key, text, color, checked, onChange) {
  const cb = el('input', {type: 'checkbox', checked: checked});
  cb.addEventListener('change', () => onChange(cb.checked));
  const sw = el('span', {className: 'sw'}); sw.style.background = color;
  boxes[kind].push({cb: cb, key: key});
  return el('label', {}, [cb, sw, text]);
}
function setAll(kind, value) {
  boxes[kind].forEach(b => { b.cb.checked = value; state[kind][b.key] = value; }); refresh();
}
function allNone(kind) {
  const a = el('a', {textContent: 'all'}), n = el('a', {textContent: 'none'});
  a.addEventListener('click', () => setAll(kind, true)); n.addEventListener('click', () => setAll(kind, false));
  return el('div', {}, [a, n]);
}
const Panel = L.Control.extend({onAdd: function () {
  const div = el('div', {className: 'panel'});
  div.appendChild(el('h4', {textContent: 'Groups (95% KDE home range)'}));
  DATA.groups.forEach(g => div.appendChild(checkRow('groups', g.name,
    g.name + ' — ' + g.area.toFixed(2) + ' km²', g.color, true,
    v => { state.groups[g.name] = v; refresh(); })));
  div.appendChild(allNone('groups'));
  div.appendChild(el('h4', {textContent: 'Behaviour (relative use)'}));
  cats.forEach(c => div.appendChild(checkRow('cats', c.name, c.name, c.color, state.cats[c.name],
    v => { state.cats[c.name] = v; refresh(); })));
  div.appendChild(allNone('cats'));
  div.appendChild(el('h4', {textContent: 'Display'}));
  const gcb = el('input', {type: 'checkbox', checked: false});
  gcb.addEventListener('change', () => { state.gps = gcb.checked; refresh(); });
  div.appendChild(el('label', {}, [gcb, 'GPS fixes']));
  const acb = el('input', {type: 'checkbox', checked: false});
  acb.addEventListener('change', () => { state.all = acb.checked; refresh(); });
  div.appendChild(el('label', {}, [acb, 'Overall use (all points, 95% KDE)']));
  const sl = el('input', {type: 'range', min: 0.1, max: 1, step: 0.05, value: state.opacity});
  sl.addEventListener('input', () => {
    state.opacity = parseFloat(sl.value);
    DATA.groups.forEach(g => {
      g.layers.all.setOpacity(state.opacity);
      Object.values(g.layers.heat).forEach(l => l.setOpacity(state.opacity));
    });
  });
  div.appendChild(el('label', {}, ['Heat opacity ', sl]));
  const bar = el('div', {className: 'bar'}); bar.style.background = DATA.gradient;
  div.appendChild(el('h4', {textContent: 'Behaviour: how common compared with the range overall'}));
  div.appendChild(bar);
  div.appendChild(el('div', {className: 'scale'}, [el('span', {textContent: 'rarer'}), el('span', {textContent: 'average'}), el('span', {textContent: '2x or more'})]));
  div.appendChild(el('div', {className: 'note', textContent:
    'Colour = how common that behaviour is at each spot compared with its share of records over the whole home range ' +
    '(middle of the scale = same as the range overall). Show one behaviour at a time for the clearest read. ' +
    'Black-cased lines = 95% home range.'}));
  L.DomEvent.disableClickPropagation(div); L.DomEvent.disableScrollPropagation(div);
  return div;
}});
new Panel({position: 'topright'}).addTo(map);
map.fitBounds(bounds);
refresh();
</script></body></html>"""

gradient = "linear-gradient(to right," + ",".join(VIRIDIS) + ")"
data = dict(categories=[dict(name=c, color=gradient) for c in CATEGORIES], gradient=gradient, groups=map_groups)
page = PAGE.replace("__DATA__", json.dumps(data, separators=(",", ":")))

if home_plot is not None:
    display(home_plot)

if hr_summary is not None:
    display(hr_summary)

if budget_plot is not None:
    display(budget_plot)

if env_show is not None:
    display(env_show)

if env_fx is not None:
    display(HTML(env_fx))

if spread_show is not None:
    display(spread_show)

display(frame(page, 760))