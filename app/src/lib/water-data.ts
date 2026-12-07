export interface WaterScore {
  status: "ok" | "unavailable";
  unavailable_reasons: string[];
  overall_score: number | null;
  grade: string;
  grade_label: string;
  quality: {
    status: "ok" | "unavailable";
    quality_score: number | null;
    quality_grade: string;
    violation_count: number;
    systems_checked: number;
    pfas_risk: string;
  };
  drought: {
    status: "ok" | "unavailable";
    drought_level: string | null;
    drought_score: number | null;
    description: string;
    risk: string;
  };
  flood: {
    status: "ok" | "unavailable";
    flood_status: string;
    flood_score: number | null;
    risk: string;
    nearby_gauges: number;
    alerts?: string[];
  };
  streamflow: {
    stations: { name: string; flow_cfs: number; status: string }[];
    station_count: number;
  };
  concerns: { area: string; severity: string; detail: string }[];
  location: {
    lat: number;
    lon: number;
    city: string;
    state: string;
  };
}

interface GeoLocation {
  lat: number;
  lon: number;
  city: string;
  state: string;
}

const DROUGHT_LEVELS: Record<string, { score: number; description: string; risk: string }> = {
  None: { score: 0, description: "No drought", risk: "low" },
  D0: { score: 1, description: "Abnormally dry", risk: "low" },
  D1: { score: 2, description: "Moderate drought", risk: "moderate" },
  D2: { score: 3, description: "Severe drought", risk: "high" },
  D3: { score: 4, description: "Extreme drought", risk: "very_high" },
  D4: { score: 5, description: "Exceptional drought", risk: "critical" },
};

async function fetchJsonWithTimeout(url: string, timeoutMs = 8000): Promise<unknown> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(url, {
      signal: controller.signal,
      headers: { Accept: "application/json" },
      next: { revalidate: 900 },
    });
    if (!res.ok) {
      throw new Error(`http_${res.status}`);
    }
    return await res.json();
  } finally {
    clearTimeout(timer);
  }
}

async function geocodeZip(zip: string): Promise<GeoLocation | null> {
  try {
    const data = (await fetchJsonWithTimeout(`https://api.zippopotam.us/us/${zip}`, 6000)) as {
      places?: Array<{
        "place name"?: string;
        "state abbreviation"?: string;
        latitude?: string;
        longitude?: string;
      }>;
    };
    const place = data.places?.[0];
    if (!place?.latitude || !place?.longitude) return null;
    const lat = Number.parseFloat(place.latitude);
    const lon = Number.parseFloat(place.longitude);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
    return {
      lat,
      lon,
      city: place["place name"] ?? "Unknown",
      state: place["state abbreviation"] ?? "US",
    };
  } catch {
    return null;
  }
}

async function resolveCountyFips(lat: number, lon: number): Promise<string | null> {
  try {
    const url = `https://geocoding.geo.census.gov/geocoder/geographies/coordinates?x=${lon}&y=${lat}&benchmark=Public_AR_Current&vintage=Current_Current&format=json`;
    const data = (await fetchJsonWithTimeout(url, 8000)) as {
      result?: { geographies?: { Counties?: Array<{ GEOID?: string }> } };
    };
    const geoid = data?.result?.geographies?.Counties?.[0]?.GEOID?.trim();
    return geoid && /^\d{5}$/.test(geoid) ? geoid : null;
  } catch {
    return null;
  }
}

function formatUsdmDate(date: Date): string {
  const mm = String(date.getUTCMonth() + 1).padStart(2, "0");
  const dd = String(date.getUTCDate()).padStart(2, "0");
  const yyyy = date.getUTCFullYear();
  return `${mm}/${dd}/${yyyy}`;
}

interface EchoWaterSystem {
  PWSName?: string;
  CurrVioFlag?: string;
  SeriousViolator?: string;
  HealthFlag?: string;
  RulesVio?: string;
  RulesVio3yr?: string;
  SDWAContaminants?: string | null;
  SDWAContaminantsInCurViol?: string | null;
  SDWAContaminantsInViol3yr?: string | null;
}

async function fetchQuality(countyFips: string | null): Promise<{
  status: "ok" | "unavailable";
  reason?: string;
  quality_score: number | null;
  quality_grade: string;
  violation_count: number;
  systems_checked: number;
  pfas_risk: string;
}> {
  if (!countyFips) {
    return {
      status: "unavailable",
      reason: "epa_echo: county FIPS unavailable",
      quality_score: null,
      quality_grade: "unavailable",
      violation_count: 0,
      systems_checked: 0,
      pfas_risk: "unknown",
    };
  }

  try {
    const queryUrl = `https://echodata.epa.gov/echo/sdw_rest_services.get_systems?output=JSON&p_fips=${countyFips}&p_act=Y&responseset=10`;
    const queryData = (await fetchJsonWithTimeout(queryUrl)) as {
      Results?: {
        Error?: { ErrorMessage?: string };
        QueryRows?: string;
        QueryID?: string;
        WaterSystems?: EchoWaterSystem[];
      };
    };
    const resultsObj = queryData?.Results;
    if (!resultsObj || typeof resultsObj !== "object" || resultsObj.Error) {
      return {
        status: "unavailable",
        reason: `epa_echo: ${resultsObj?.Error?.ErrorMessage ?? "unexpected payload shape"}`,
        quality_score: null,
        quality_grade: "unavailable",
        violation_count: 0,
        systems_checked: 0,
        pfas_risk: "unknown",
      };
    }

    let systems: EchoWaterSystem[];
    const totalRows = Number.parseInt(resultsObj.QueryRows ?? "0", 10);
    if (Array.isArray(resultsObj.WaterSystems)) {
      systems = resultsObj.WaterSystems;
    } else if (Number.isFinite(totalRows) && totalRows === 0) {
      systems = [];
    } else if (resultsObj.QueryID) {
      const qidUrl = `https://echodata.epa.gov/echo/sdw_rest_services.get_qid?output=JSON&qid=${encodeURIComponent(resultsObj.QueryID)}&responseset=10`;
      const qidData = (await fetchJsonWithTimeout(qidUrl)) as {
        Results?: { WaterSystems?: EchoWaterSystem[] };
      };
      if (!Array.isArray(qidData?.Results?.WaterSystems)) {
        return {
          status: "unavailable",
          reason: "epa_echo: missing WaterSystems list",
          quality_score: null,
          quality_grade: "unavailable",
          violation_count: 0,
          systems_checked: 0,
          pfas_risk: "unknown",
        };
      }
      systems = qidData.Results.WaterSystems;
    } else {
      return {
        status: "unavailable",
        reason: "epa_echo: missing QueryID",
        quality_score: null,
        quality_grade: "unavailable",
        violation_count: 0,
        systems_checked: 0,
        pfas_risk: "unknown",
      };
    }

    const violators = systems.filter((s) => {
      const curr = String(s.CurrVioFlag ?? "").trim() === "1";
      const serious = String(s.SeriousViolator ?? "").trim().toLowerCase() === "yes";
      const health = String(s.HealthFlag ?? "").trim().toLowerCase() === "yes";
      const rules = Number.parseInt(s.RulesVio ?? "0", 10) > 0;
      const rules3yr = Number.parseInt(s.RulesVio3yr ?? "0", 10) > 0;
      return curr || serious || health || rules || rules3yr;
    });

    const violationCount = violators.length;
    const systemsChecked = Number.isFinite(totalRows) && totalRows > 0 ? totalRows : systems.length;
    const hasPfas = systems.some((s) =>
      /pfos|pfoa|pfas/i.test(
        `${s.SDWAContaminantsInCurViol ?? ""} ${s.SDWAContaminantsInViol3yr ?? ""} ${s.SDWAContaminants ?? ""}`
      )
    );

    let qualityScore = 85;
    let qualityGrade = "good";
    if (violationCount > 2) {
      qualityScore = Math.max(10, 60 - violationCount * 10);
      qualityGrade = "poor";
    } else if (violationCount > 0) {
      qualityScore = 60;
      qualityGrade = "fair";
    }

    return {
      status: "ok",
      quality_score: qualityScore,
      quality_grade: qualityGrade,
      violation_count: violationCount,
      systems_checked: systemsChecked,
      pfas_risk: hasPfas ? "elevated" : "no_data",
    };
  } catch (err) {
    return {
      status: "unavailable",
      reason: `epa_echo: ${err instanceof Error ? err.message : "unavailable"}`,
      quality_score: null,
      quality_grade: "unavailable",
      violation_count: 0,
      systems_checked: 0,
      pfas_risk: "unknown",
    };
  }
}

async function fetchDrought(countyFips: string | null): Promise<{
  status: "ok" | "unavailable";
  reason?: string;
  drought_level: string | null;
  drought_score: number | null;
  description: string;
  risk: string;
}> {
  if (!countyFips) {
    return {
      status: "unavailable",
      reason: "usdm_drought: county FIPS unavailable",
      drought_level: null,
      drought_score: null,
      description: "Drought status unavailable",
      risk: "unknown",
    };
  }

  try {
    const endDate = new Date();
    const startDate = new Date(endDate.getTime() - 30 * 24 * 60 * 60 * 1000);
    const url = `https://usdmdataservices.unl.edu/api/CountyStatistics/GetDroughtSeverityStatisticsByAreaPercent?aoi=${countyFips}&startdate=${encodeURIComponent(formatUsdmDate(startDate))}&enddate=${encodeURIComponent(formatUsdmDate(endDate))}&statisticsType=1`;
    const data = (await fetchJsonWithTimeout(url)) as Array<Record<string, unknown>>;
    if (!Array.isArray(data) || data.length === 0) {
      return {
        status: "unavailable",
        reason: "usdm_drought: empty response",
        drought_level: null,
        drought_score: null,
        description: "Drought status unavailable",
        risk: "unknown",
      };
    }
    const entry = [...data].sort((a, b) =>
      String(b?.mapDate ?? "").localeCompare(String(a?.mapDate ?? ""))
    )[0];
    let level = "None";
    for (const candidate of ["D4", "D3", "D2", "D1", "D0"]) {
      const raw = entry?.[candidate.toLowerCase()] ?? entry?.[candidate] ?? 0;
      if (Number(raw) > 0) {
        level = candidate;
        break;
      }
    }
    const info = DROUGHT_LEVELS[level] ?? DROUGHT_LEVELS.None;
    return {
      status: "ok",
      drought_level: level,
      drought_score: info.score,
      description: info.description,
      risk: info.risk,
    };
  } catch (err) {
    return {
      status: "unavailable",
      reason: `usdm_drought: ${err instanceof Error ? err.message : "unavailable"}`,
      drought_level: null,
      drought_score: null,
      description: "Drought status unavailable",
      risk: "unknown",
    };
  }
}

async function fetchFlood(lat: number, lon: number): Promise<{
  status: "ok" | "unavailable";
  reason?: string;
  flood_status: string;
  flood_score: number | null;
  risk: string;
  nearby_gauges: number;
}> {
  try {
    const url = `https://api.water.noaa.gov/nwps/v1/gauges?latitude=${lat}&longitude=${lon}&distance=50`;
    const data = (await fetchJsonWithTimeout(url)) as {
      gauges?: Array<{ status?: { floodCategory?: string } }>;
    };
    if (!Array.isArray(data?.gauges)) {
      return {
        status: "unavailable",
        reason: "noaa_nwps: missing gauges array",
        flood_status: "unavailable",
        flood_score: null,
        risk: "unknown",
        nearby_gauges: 0,
      };
    }

    let floodStatus = "normal";
    let floodScore = 0;
    for (const gauge of data.gauges.slice(0, 5)) {
      const cat = (gauge.status?.floodCategory ?? "no_flooding").toLowerCase();
      if (cat === "major") {
        floodStatus = "major_flooding";
        floodScore = Math.max(floodScore, 90);
      } else if (cat === "moderate") {
        floodStatus = "moderate_flooding";
        floodScore = Math.max(floodScore, 70);
      } else if (cat === "minor") {
        floodStatus = "minor_flooding";
        floodScore = Math.max(floodScore, 50);
      } else if (cat === "action") {
        if (floodStatus === "normal") floodStatus = "watch";
        floodScore = Math.max(floodScore, 30);
      }
    }

    const risk =
      floodScore >= 80
        ? "critical"
        : floodScore >= 60
        ? "high"
        : floodScore >= 40
        ? "moderate"
        : floodScore >= 20
        ? "low"
        : "minimal";

    return {
      status: "ok",
      flood_status: floodStatus,
      flood_score: floodScore,
      risk,
      nearby_gauges: data.gauges.length,
    };
  } catch (err) {
    return {
      status: "unavailable",
      reason: `noaa_nwps: ${err instanceof Error ? err.message : "unavailable"}`,
      flood_status: "unavailable",
      flood_score: null,
      risk: "unknown",
      nearby_gauges: 0,
    };
  }
}

async function fetchStreamflow(lat: number, lon: number): Promise<{
  stations: { name: string; flow_cfs: number; status: string }[];
  station_count: number;
}> {
  try {
    const bbox = [
      (lon - 0.35).toFixed(4),
      (lat - 0.35).toFixed(4),
      (lon + 0.35).toFixed(4),
      (lat + 0.35).toFixed(4),
    ].join(",");
    const url = `https://waterservices.usgs.gov/nwis/iv/?format=json&bBox=${bbox}&parameterCd=00060&siteStatus=active`;
    const data = (await fetchJsonWithTimeout(url, 6000)) as {
      value?: {
        timeSeries?: Array<{
          sourceInfo?: { siteName?: string };
          values?: Array<{ value?: Array<{ value?: string }> }>;
        }>;
      };
    };
    const series = data?.value?.timeSeries ?? [];
    const stations = series
      .slice(0, 5)
      .map((ts) => {
        const rawVal = ts.values?.[0]?.value?.[0]?.value ?? "0";
        const cfs = Number.parseFloat(rawVal);
        return {
          name: ts.sourceInfo?.siteName ?? "USGS Station",
          flow_cfs: Number.isFinite(cfs) ? Math.round(cfs) : 0,
          status: "active",
        };
      })
      .filter((s) => s.flow_cfs >= 0);

    return { stations, station_count: series.length };
  } catch {
    return { stations: [], station_count: 0 };
  }
}

export async function computeWaterScore(zip: string): Promise<WaterScore | null> {
  const location = await geocodeZip(zip);
  if (!location) return null;

  const countyFips = await resolveCountyFips(location.lat, location.lon);

  const [quality, drought, flood, streamflow] = await Promise.all([
    fetchQuality(countyFips),
    fetchDrought(countyFips),
    fetchFlood(location.lat, location.lon),
    fetchStreamflow(location.lat, location.lon),
  ]);

  const unavailableReasons = [quality.reason, drought.reason, flood.reason].filter(
    (r): r is string => Boolean(r)
  );

  // Fail closed: abstain rather than fabricating a clean composite when a federal source fails.
  if (
    unavailableReasons.length > 0 ||
    quality.quality_score === null ||
    drought.drought_score === null ||
    flood.flood_score === null
  ) {
    return {
      status: "unavailable",
      unavailable_reasons: unavailableReasons,
      overall_score: null,
      grade: "UNAVAILABLE",
      grade_label: "Unavailable",
      quality,
      drought,
      flood,
      streamflow,
      concerns: unavailableReasons.map((detail) => ({
        area: "source_availability",
        severity: "moderate",
        detail: `Upstream source unavailable (${detail}). No score issued.`,
      })),
      location,
    };
  }

  const droughtComponent = Math.max(0, 100 - drought.drought_score * 20);
  const floodComponent = Math.max(0, 100 - flood.flood_score);
  const overall = Math.max(
    0,
    Math.min(
      100,
      Math.round(
        quality.quality_score * 0.45 + droughtComponent * 0.3 + floodComponent * 0.25
      )
    )
  );

  const [grade, gradeLabel] =
    overall >= 90
      ? ["A", "Excellent"]
      : overall >= 75
      ? ["B", "Good"]
      : overall >= 60
      ? ["C", "Fair"]
      : overall >= 40
      ? ["D", "Poor"]
      : ["F", "Critical"];

  const concerns: { area: string; severity: string; detail: string }[] = [];
  if (quality.quality_score < 60) {
    concerns.push({
      area: "water_quality",
      severity: quality.quality_score < 40 ? "high" : "moderate",
      detail: `Water quality score: ${quality.quality_score}/100`,
    });
  }
  if (drought.drought_score >= 2) {
    concerns.push({
      area: "drought",
      severity: drought.risk,
      detail: drought.description,
    });
  }
  if (flood.flood_score >= 30) {
    concerns.push({
      area: "flood_risk",
      severity: flood.risk,
      detail: `Flood status: ${flood.flood_status.replace(/_/g, " ")}`,
    });
  }

  return {
    status: "ok",
    unavailable_reasons: [],
    overall_score: overall,
    grade,
    grade_label: gradeLabel,
    quality,
    drought,
    flood,
    streamflow,
    concerns,
    location,
  };
}
