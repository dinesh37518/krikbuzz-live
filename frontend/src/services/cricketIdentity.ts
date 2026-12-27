/**
 * Centralized Cricket Identity & Media Resolution Layer (Phase 10.4).
 *
 * Guarantees consistent, authentic entity identities across Home, Explorer,
 * Live Scores, Series, Teams, Players, Search, and Match Centre:
 * - Never assigns AI-generated player portraits or random stock photos.
 * - Uses only validated open-licensed player photographs (Wikimedia Commons) with attribution.
 * - Never invents franchise or tournament logos.
 * - Canonicalizes all 10 IPL franchises (plus aliases), BBL, PSL, SA20, CPL, The Hundred, and ILT20.
 * - Strictly distinguishes national teams, franchise teams, and domestic state teams
 *   (e.g., Delhi domestic != Delhi Capitals IPL; Canada national != Canterbury domestic).
 */

import type { PlayerPhotoMeta } from "../types/api";
import manifestData from "../data/playerPhotosManifest.json";

export type EntityType =
  | "national_team"
  | "franchise_team"
  | "domestic_team"
  | "player"
  | "tournament";

export interface FranchiseIdentityEntry {
  canonicalId: string;
  canonicalName: string;
  shortCode: string;
  competition: "IPL" | "BBL" | "PSL" | "SA20" | "CPL" | "The Hundred" | "ILT20";
  country: string;
}

export interface ResolvedIdentityMedia {
  canonicalId: string;
  entityType: EntityType;
  displayName: string;
  shortCode: string;
  country: string | null;
  isoCode: string | null;
  competition: string | null;
  imageUrl: string | null;
  sourceAttribution: string | null;
  licenseNote: string | null;
  badgeClasses: string | null;
  isPlaceholder: boolean;
}

// Distinctive official-team-inspired accent classes for clean abbreviation/monogram fallback badges
// (used when no open-licensed/provider-supplied franchise logo asset exists — never fake crests).
export const IPL_FRANCHISE_BADGE_CLASSES: Record<string, string> = {
  "chennai-super-kings": "border-amber-400/60 bg-amber-400/15 text-amber-300",
  "mumbai-indians": "border-blue-400/60 bg-blue-500/20 text-blue-200",
  "royal-challengers-bengaluru": "border-red-500/60 bg-red-600/20 text-amber-200",
  "kolkata-knight-riders": "border-purple-400/60 bg-purple-600/25 text-amber-200",
  "sunrisers-hyderabad": "border-orange-400/60 bg-orange-500/20 text-orange-200",
  "rajasthan-royals": "border-pink-400/60 bg-pink-500/20 text-pink-200",
  "delhi-capitals": "border-sky-400/60 bg-blue-600/20 text-rose-200",
  "punjab-kings": "border-rose-400/60 bg-rose-600/20 text-rose-100",
  "gujarat-titans": "border-indigo-300/55 bg-slate-800/85 text-amber-200",
  "lucknow-super-giants": "border-cyan-400/60 bg-cyan-500/15 text-cyan-200",
};

// Unambiguous extra search aliases (domestic state names Mumbai/Delhi/Gujarat/Punjab/Rajasthan/Hyderabad excluded).
const EXTRA_FRANCHISE_ALIASES: Record<string, string[]> = {
  "chennai-super-kings": ["chennai", "chennai super kings ipl", "csk ipl"],
  "mumbai-indians": ["mumbai indians ipl", "mi ipl"],
  "royal-challengers-bengaluru": [
    "royal challengers bangalore",
    "bengaluru royal challengers",
    "bangalore royal challengers",
    "rcb ipl",
  ],
  "kolkata-knight-riders": ["kolkata", "kolkata knight riders ipl", "kkr ipl"],
  "sunrisers-hyderabad": ["sunrisers hyderabad ipl", "srh ipl"],
  "rajasthan-royals": ["rajasthan royals ipl", "rr ipl"],
  "delhi-capitals": ["delhi daredevils", "delhi capitals ipl", "dc ipl"],
  "punjab-kings": ["kings xi punjab", "kxip", "punjab kings ipl", "pbks ipl"],
  "gujarat-titans": ["gujarat titans ipl", "gt ipl"],
  "lucknow-super-giants": ["lucknow", "lucknow super giants ipl", "lsg ipl"],
};

function normalizeLookupText(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

// Canonical franchise registry covering all 10 IPL franchises, 8 BBL franchises,
// plus major PSL, SA20, CPL, The Hundred, and ILT20 clubs.
// Domestic state names (Delhi, Mumbai, Gujarat, Punjab, Rajasthan) are intentionally NOT aliased here.
const FRANCHISE_CANONICAL_MAP: Record<string, FranchiseIdentityEntry> = {
  // IPL (all 10 current franchises + official historical aliases)
  "chennai super kings": { canonicalId: "chennai-super-kings", canonicalName: "Chennai Super Kings", shortCode: "CSK", competition: "IPL", country: "India" },
  "mumbai indians": { canonicalId: "mumbai-indians", canonicalName: "Mumbai Indians", shortCode: "MI", competition: "IPL", country: "India" },
  "royal challengers bengaluru": { canonicalId: "royal-challengers-bengaluru", canonicalName: "Royal Challengers Bengaluru", shortCode: "RCB", competition: "IPL", country: "India" },
  "royal challengers bangalore": { canonicalId: "royal-challengers-bengaluru", canonicalName: "Royal Challengers Bengaluru", shortCode: "RCB", competition: "IPL", country: "India" },
  "kolkata knight riders": { canonicalId: "kolkata-knight-riders", canonicalName: "Kolkata Knight Riders", shortCode: "KKR", competition: "IPL", country: "India" },
  "sunrisers hyderabad": { canonicalId: "sunrisers-hyderabad", canonicalName: "Sunrisers Hyderabad", shortCode: "SRH", competition: "IPL", country: "India" },
  "rajasthan royals": { canonicalId: "rajasthan-royals", canonicalName: "Rajasthan Royals", shortCode: "RR", competition: "IPL", country: "India" },
  "delhi capitals": { canonicalId: "delhi-capitals", canonicalName: "Delhi Capitals", shortCode: "DC", competition: "IPL", country: "India" },
  "delhi daredevils": { canonicalId: "delhi-capitals", canonicalName: "Delhi Capitals", shortCode: "DC", competition: "IPL", country: "India" },
  "punjab kings": { canonicalId: "punjab-kings", canonicalName: "Punjab Kings", shortCode: "PBKS", competition: "IPL", country: "India" },
  "kings xi punjab": { canonicalId: "punjab-kings", canonicalName: "Punjab Kings", shortCode: "PBKS", competition: "IPL", country: "India" },
  "gujarat titans": { canonicalId: "gujarat-titans", canonicalName: "Gujarat Titans", shortCode: "GT", competition: "IPL", country: "India" },
  "lucknow super giants": { canonicalId: "lucknow-super-giants", canonicalName: "Lucknow Super Giants", shortCode: "LSG", competition: "IPL", country: "India" },
  // BBL (all 8 franchises)
  "adelaide strikers": { canonicalId: "adelaide-strikers", canonicalName: "Adelaide Strikers", shortCode: "ADS", competition: "BBL", country: "Australia" },
  "brisbane heat": { canonicalId: "brisbane-heat", canonicalName: "Brisbane Heat", shortCode: "BRH", competition: "BBL", country: "Australia" },
  "hobart hurricanes": { canonicalId: "hobart-hurricanes", canonicalName: "Hobart Hurricanes", shortCode: "HBH", competition: "BBL", country: "Australia" },
  "melbourne renegades": { canonicalId: "melbourne-renegades", canonicalName: "Melbourne Renegades", shortCode: "MLR", competition: "BBL", country: "Australia" },
  "melbourne stars": { canonicalId: "melbourne-stars", canonicalName: "Melbourne Stars", shortCode: "MLS", competition: "BBL", country: "Australia" },
  "perth scorchers": { canonicalId: "perth-scorchers", canonicalName: "Perth Scorchers", shortCode: "PRS", competition: "BBL", country: "Australia" },
  "sydney sixers": { canonicalId: "sydney-sixers", canonicalName: "Sydney Sixers", shortCode: "SYS", competition: "BBL", country: "Australia" },
  "sydney thunder": { canonicalId: "sydney-thunder", canonicalName: "Sydney Thunder", shortCode: "SYT", competition: "BBL", country: "Australia" },
  // PSL
  "islamabad united": { canonicalId: "islamabad-united", canonicalName: "Islamabad United", shortCode: "IU", competition: "PSL", country: "Pakistan" },
  "karachi kings": { canonicalId: "karachi-kings", canonicalName: "Karachi Kings", shortCode: "KK", competition: "PSL", country: "Pakistan" },
  "lahore qalandars": { canonicalId: "lahore-qalandars", canonicalName: "Lahore Qalandars", shortCode: "LQ", competition: "PSL", country: "Pakistan" },
  "multan sultans": { canonicalId: "multan-sultans", canonicalName: "Multan Sultans", shortCode: "MS", competition: "PSL", country: "Pakistan" },
  "peshawar zalmi": { canonicalId: "peshawar-zalmi", canonicalName: "Peshawar Zalmi", shortCode: "PZ", competition: "PSL", country: "Pakistan" },
  "quetta gladiators": { canonicalId: "quetta-gladiators", canonicalName: "Quetta Gladiators", shortCode: "QG", competition: "PSL", country: "Pakistan" },
  // SA20
  "mi cape town": { canonicalId: "mi-cape-town", canonicalName: "MI Cape Town", shortCode: "MICT", competition: "SA20", country: "South Africa" },
  "durbans super giants": { canonicalId: "durbans-super-giants", canonicalName: "Durban's Super Giants", shortCode: "DSG", competition: "SA20", country: "South Africa" },
  "durban's super giants": { canonicalId: "durbans-super-giants", canonicalName: "Durban's Super Giants", shortCode: "DSG", competition: "SA20", country: "South Africa" },
  "joburg super kings": { canonicalId: "joburg-super-kings", canonicalName: "Joburg Super Kings", shortCode: "JSK", competition: "SA20", country: "South Africa" },
  "paarl royals": { canonicalId: "paarl-royals", canonicalName: "Paarl Royals", shortCode: "PR", competition: "SA20", country: "South Africa" },
  "pretoria capitals": { canonicalId: "pretoria-capitals", canonicalName: "Pretoria Capitals", shortCode: "PC", competition: "SA20", country: "South Africa" },
  "sunrisers eastern cape": { canonicalId: "sunrisers-eastern-cape", canonicalName: "Sunrisers Eastern Cape", shortCode: "SEC", competition: "SA20", country: "South Africa" },
  // CPL
  "trinbago knight riders": { canonicalId: "trinbago-knight-riders", canonicalName: "Trinbago Knight Riders", shortCode: "TKR", competition: "CPL", country: "West Indies" },
  "guyana amazon warriors": { canonicalId: "guyana-amazon-warriors", canonicalName: "Guyana Amazon Warriors", shortCode: "GAW", competition: "CPL", country: "West Indies" },
  "barbados royals": { canonicalId: "barbados-royals", canonicalName: "Barbados Royals", shortCode: "BR", competition: "CPL", country: "West Indies" },
  "jamaica tallawahs": { canonicalId: "jamaica-tallawahs", canonicalName: "Jamaica Tallawahs", shortCode: "JT", competition: "CPL", country: "West Indies" },
  "saint lucia kings": { canonicalId: "saint-lucia-kings", canonicalName: "Saint Lucia Kings", shortCode: "SLK", competition: "CPL", country: "West Indies" },
  "st kitts and nevis patriots": { canonicalId: "st-kitts-and-nevis-patriots", canonicalName: "St Kitts and Nevis Patriots", shortCode: "SNP", competition: "CPL", country: "West Indies" },
  "antigua and barbuda falcons": { canonicalId: "antigua-and-barbuda-falcons", canonicalName: "Antigua and Barbuda Falcons", shortCode: "ABF", competition: "CPL", country: "West Indies" },
  // The Hundred
  "birmingham phoenix": { canonicalId: "birmingham-phoenix", canonicalName: "Birmingham Phoenix", shortCode: "BPH", competition: "The Hundred", country: "England" },
  "london spirit": { canonicalId: "london-spirit", canonicalName: "London Spirit", shortCode: "LNS", competition: "The Hundred", country: "England" },
  "manchester originals": { canonicalId: "manchester-originals", canonicalName: "Manchester Originals", shortCode: "MNR", competition: "The Hundred", country: "England" },
  "northern superchargers": { canonicalId: "northern-superchargers", canonicalName: "Northern Superchargers", shortCode: "NOS", competition: "The Hundred", country: "England" },
  "oval invincibles": { canonicalId: "oval-invincibles", canonicalName: "Oval Invincibles", shortCode: "OVI", competition: "The Hundred", country: "England" },
  "southern brave": { canonicalId: "southern-brave", canonicalName: "Southern Brave", shortCode: "SOB", competition: "The Hundred", country: "England" },
  "trent rockets": { canonicalId: "trent-rockets", canonicalName: "Trent Rockets", shortCode: "TRT", competition: "The Hundred", country: "England" },
  "welsh fire": { canonicalId: "welsh-fire", canonicalName: "Welsh Fire", shortCode: "WEF", competition: "The Hundred", country: "England" },
  // ILT20
  "abu dhabi knight riders": { canonicalId: "abu-dhabi-knight-riders", canonicalName: "Abu Dhabi Knight Riders", shortCode: "ADKR", competition: "ILT20", country: "UAE" },
  "desert vipers": { canonicalId: "desert-vipers", canonicalName: "Desert Vipers", shortCode: "DV", competition: "ILT20", country: "UAE" },
  "dubai capitals": { canonicalId: "dubai-capitals", canonicalName: "Dubai Capitals", shortCode: "DCAP", competition: "ILT20", country: "UAE" },
  "gulf giants": { canonicalId: "gulf-giants", canonicalName: "Gulf Giants", shortCode: "GG", competition: "ILT20", country: "UAE" },
  "mi emirates": { canonicalId: "mi-emirates", canonicalName: "MI Emirates", shortCode: "MIE", competition: "ILT20", country: "UAE" },
  "sharjah warriorz": { canonicalId: "sharjah-warriorz", canonicalName: "Sharjah Warriorz", shortCode: "SW", competition: "ILT20", country: "UAE" },
  "sharjah warriors": { canonicalId: "sharjah-warriorz", canonicalName: "Sharjah Warriorz", shortCode: "SW", competition: "ILT20", country: "UAE" },
};

const NATIONAL_ISO_MAP: Record<string, { country: string; iso: string }> = {
  india: { country: "India", iso: "IN" },
  australia: { country: "Australia", iso: "AU" },
  england: { country: "England", iso: "GB" },
  pakistan: { country: "Pakistan", iso: "PK" },
  "south africa": { country: "South Africa", iso: "ZA" },
  "new zealand": { country: "New Zealand", iso: "NZ" },
  "sri lanka": { country: "Sri Lanka", iso: "LK" },
  bangladesh: { country: "Bangladesh", iso: "BD" },
  "west indies": { country: "West Indies", iso: "WI" },
  afghanistan: { country: "Afghanistan", iso: "AF" },
  zimbabwe: { country: "Zimbabwe", iso: "ZW" },
  ireland: { country: "Ireland", iso: "IE" },
  scotland: { country: "Scotland", iso: "GB" },
  netherlands: { country: "Netherlands", iso: "NL" },
  nepal: { country: "Nepal", iso: "NP" },
  "united states": { country: "United States", iso: "US" },
  usa: { country: "United States", iso: "US" },
  uae: { country: "UAE", iso: "AE" },
  "united arab emirates": { country: "UAE", iso: "AE" },
  oman: { country: "Oman", iso: "OM" },
  namibia: { country: "Namibia", iso: "NA" },
  thailand: { country: "Thailand", iso: "TH" },
  singapore: { country: "Singapore", iso: "SG" },
  philippines: { country: "Philippines", iso: "PH" },
  bhutan: { country: "Bhutan", iso: "BT" },
  malaysia: { country: "Malaysia", iso: "MY" },
  "hong kong": { country: "Hong Kong", iso: "HK" },
  canada: { country: "Canada", iso: "CA" },
  kenya: { country: "Kenya", iso: "KE" },
  uganda: { country: "Uganda", iso: "UG" },
  "papua new guinea": { country: "Papua New Guinea", iso: "PG" },
  png: { country: "Papua New Guinea", iso: "PG" },
  japan: { country: "Japan", iso: "JP" },
  qatar: { country: "Qatar", iso: "QA" },
  kuwait: { country: "Kuwait", iso: "KW" },
  bahrain: { country: "Bahrain", iso: "BH" },
  "saudi arabia": { country: "Saudi Arabia", iso: "SA" },
  germany: { country: "Germany", iso: "DE" },
  italy: { country: "Italy", iso: "IT" },
  jersey: { country: "Jersey", iso: "JE" },
  bermuda: { country: "Bermuda", iso: "BM" },
  nigeria: { country: "Nigeria", iso: "NG" },
  tanzania: { country: "Tanzania", iso: "TZ" },
  rwanda: { country: "Rwanda", iso: "RW" },
  indonesia: { country: "Indonesia", iso: "ID" },
  china: { country: "China", iso: "CN" },
  myanmar: { country: "Myanmar", iso: "MM" },
};

const TEAM_SUFFIX_RE = /\s+(?:women|women's|womens|men|men's|mens|u19|under[- ]19|a|xi)$/i;

export function makeEntitySlug(value: string): string {
  return value.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "unknown";
}

export function isSafeHttpsImageUrl(url: string | null | undefined): url is string {
  if (!url || typeof url !== "string") return false;
  const trimmed = url.trim();
  if (!trimmed.startsWith("https://")) return false;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === "https:" && Boolean(parsed.hostname);
  } catch {
    return false;
  }
}

export function lookupFranchiseIdentity(name: string): FranchiseIdentityEntry | null {
  const normalized = normalizeLookupText(name);
  if (!normalized) return null;
  const base = normalized.replace(/\s+(?:women|womens|w)$/, "").trim();
  for (const candidate of [normalized, base]) {
    if (candidate in FRANCHISE_CANONICAL_MAP) {
      return FRANCHISE_CANONICAL_MAP[candidate] ?? null;
    }
    const stripped = candidate.replace(/\s+s\s+/g, "s ");
    if (stripped in FRANCHISE_CANONICAL_MAP) {
      return FRANCHISE_CANONICAL_MAP[stripped] ?? null;
    }
  }
  // Exact short-code or unambiguous alias match (e.g. "C.S.K." -> "c s k" -> compact "csk").
  const compact = normalized.replace(/\s+/g, "");
  for (const entry of Object.values(FRANCHISE_CANONICAL_MAP)) {
    if (
      entry.canonicalId.replace(/-/g, " ") === base ||
      entry.shortCode.toLowerCase() === compact
    ) {
      return entry;
    }
    const extras = EXTRA_FRANCHISE_ALIASES[entry.canonicalId] ?? [];
    if (extras.some((a) => normalizeLookupText(a) === base || normalizeLookupText(a).replace(/\s+/g, "") === compact)) {
      return entry;
    }
  }
  return null;
}

export function getKnownIplFranchises(): FranchiseIdentityEntry[] {
  const seen = new Set<string>();
  const out: FranchiseIdentityEntry[] = [];
  for (const entry of Object.values(FRANCHISE_CANONICAL_MAP)) {
    if (entry.competition !== "IPL" || seen.has(entry.canonicalId)) continue;
    seen.add(entry.canonicalId);
    out.push(entry);
  }
  return out;
}

export function searchCanonicalFranchises(rawQuery: string): FranchiseIdentityEntry[] {
  const normalized = normalizeLookupText(rawQuery);
  if (!normalized) return [];
  const compact = normalized.replace(/\s+/g, "");
  // Return exact short-code/alias hit exclusively (prevents 'C.S.K.' -> ['c','s','k'] matching unrelated clubs).
  if (compact.length >= 2) {
    const exactMatch = lookupFranchiseIdentity(rawQuery);
    if (exactMatch) {
      const exactNorm = normalizeLookupText(exactMatch.canonicalName);
      const exactExtras = EXTRA_FRANCHISE_ALIASES[exactMatch.canonicalId] ?? [];
      const isShortOrExact =
        exactMatch.shortCode.toLowerCase() === compact ||
        exactNorm === normalized ||
        exactExtras.some(
          (a) => normalizeLookupText(a) === normalized || normalizeLookupText(a).replace(/\s+/g, "") === compact,
        );
      if (isShortOrExact) {
        return [exactMatch];
      }
    }
  }
  const tokens = normalized.split(" ").filter(Boolean);
  if (tokens.length === 0) return [];
  const seen = new Set<string>();
  const out: FranchiseIdentityEntry[] = [];
  const aliasesById = new Map<string, string[]>();
  for (const [alias, entry] of Object.entries(FRANCHISE_CANONICAL_MAP)) {
    const arr = aliasesById.get(entry.canonicalId) ?? [];
    arr.push(alias);
    aliasesById.set(entry.canonicalId, arr);
  }
  for (const entry of Object.values(FRANCHISE_CANONICAL_MAP)) {
    if (seen.has(entry.canonicalId)) continue;
    const aliases = aliasesById.get(entry.canonicalId) ?? [];
    const extras = EXTRA_FRANCHISE_ALIASES[entry.canonicalId] ?? [];
    const compFull =
      entry.competition === "IPL"
        ? "indian premier league"
        : entry.competition === "BBL"
          ? "big bash league"
          : "";
    const haystack = normalizeLookupText(
      [
        entry.canonicalName,
        entry.shortCode,
        entry.competition,
        compFull,
        "franchise",
        aliases.join(" "),
        extras.join(" "),
      ].join(" "),
    );
    const haystackWords = haystack.split(" ");
    if (tokens.every((t) => haystackWords.some((w) => w.startsWith(t)))) {
      seen.add(entry.canonicalId);
      out.push(entry);
    }
  }
  return out;
}

export function getCanonicalFranchiseByIdOrAlias(idOrAlias: string): FranchiseIdentityEntry | null {
  return lookupFranchiseIdentity(idOrAlias);
}

function buildInitials(name: string, shortName?: string | null): string {
  if (shortName && shortName.trim()) {
    return shortName.trim().slice(0, 4).toUpperCase();
  }
  const letters = name
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0] ?? "")
    .join("")
    .toUpperCase();
  return letters || "CR";
}

export function resolveTeamIdentity(
  team: {
    name: string;
    short_name?: string | null;
    logo_url?: string | null;
    is_placeholder?: boolean;
    entity_type?: string | null;
    country?: string | null;
    logo_source?: string | null;
    logo_license_note?: string | null;
  },
  options?: {
    category?: string | null;
    sourceAttribution?: string | null;
  },
): ResolvedIdentityMedia {
  const franchiseMatch = !team.is_placeholder ? lookupFranchiseIdentity(team.name) : null;
  const displayName = team.is_placeholder
    ? "To be confirmed"
    : (franchiseMatch?.canonicalName ?? team.name.trim());
  const baseKey = team.name.trim().replace(TEAM_SUFFIX_RE, "").trim().toLowerCase();
  const nestedBase = baseKey.replace(TEAM_SUFFIX_RE, "").trim().toLowerCase();
  const nationalMatch = NATIONAL_ISO_MAP[baseKey] ?? NATIONAL_ISO_MAP[nestedBase];

  let entityType: EntityType = "domestic_team";
  if (franchiseMatch) {
    entityType = "franchise_team";
  } else if (
    team.entity_type === "national_team" ||
    team.entity_type === "franchise_team" ||
    team.entity_type === "domestic_team"
  ) {
    entityType = team.entity_type;
  } else if (nationalMatch) {
    entityType = "national_team";
  } else if (options?.category === "franchise") {
    entityType = "franchise_team";
  }

  const verifiedLogo =
    !team.is_placeholder && isSafeHttpsImageUrl(team.logo_url) ? team.logo_url.trim() : null;
  const attribution =
    options?.sourceAttribution ?? team.logo_source ?? (verifiedLogo ? "CricketData.org" : null);

  return {
    canonicalId: franchiseMatch
      ? `team:${franchiseMatch.canonicalId}`
      : `team:${makeEntitySlug(team.name)}`,
    entityType,
    displayName,
    shortCode: team.is_placeholder
      ? "TBC"
      : (franchiseMatch?.shortCode ?? buildInitials(team.name, team.short_name)),
    country:
      entityType === "national_team"
        ? (team.country ?? nationalMatch?.country ?? null)
        : (franchiseMatch?.country ?? null),
    isoCode: entityType === "national_team" ? (nationalMatch?.iso ?? null) : null,
    competition: franchiseMatch?.competition ?? null,
    imageUrl: verifiedLogo,
    sourceAttribution: verifiedLogo ? attribution : null,
    licenseNote: verifiedLogo
      ? (team.logo_license_note ?? "Source-provided emblem")
      : franchiseMatch
        ? "No open-licensed franchise logo bundled — distinctive abbreviation fallback"
        : null,
    badgeClasses: franchiseMatch ? (IPL_FRANCHISE_BADGE_CLASSES[franchiseMatch.canonicalId] ?? null) : null,
    isPlaceholder: Boolean(team.is_placeholder),
  };
}

const ALLOWED_PHOTO_HOSTS = new Set(["upload.wikimedia.org", "thumb.wikimedia.org"]);
const ALLOWED_LICENSES = ["cc by", "cc0", "public domain", "pd-", "godl-india", "ogl"];

function isValidVerifiedPhoto(playerId: string, raw: unknown): raw is {
  player_id: string;
  image_url: string;
  source_name: string;
  source_page_url: string;
  artist: string;
  license_name: string;
  license_url?: string | null;
} {
  if (!raw || typeof raw !== "object") return false;
  const e = raw as Record<string, unknown>;
  if (e.player_id !== playerId) return false;
  if (typeof e.image_url !== "string" || typeof e.source_page_url !== "string" || typeof e.license_name !== "string") {
    return false;
  }
  try {
    const imgU = new URL(e.image_url);
    const srcU = new URL(e.source_page_url);
    if (imgU.protocol !== "https:" || !ALLOWED_PHOTO_HOSTS.has(imgU.hostname)) return false;
    if (srcU.protocol !== "https:" || !srcU.hostname) return false;
  } catch {
    return false;
  }
  const lic = e.license_name.toLowerCase();
  if (lic.includes("fair use") || lic.includes("non-free") || lic.includes("copyrighted")) return false;
  return ALLOWED_LICENSES.some((tok) => lic.includes(tok));
}

export function lookupVerifiedPlayerPhoto(playerName: string): PlayerPhotoMeta | null {
  const slug = makeEntitySlug(playerName);
  const photos = (manifestData as { photos?: Record<string, unknown> }).photos ?? {};
  const entry = photos[slug];
  if (!isValidVerifiedPhoto(slug, entry)) return null;
  return {
    url: entry.image_url,
    source_name: entry.source_name || "Wikimedia Commons",
    source_page_url: entry.source_page_url,
    artist: entry.artist || "Wikimedia Commons contributor",
    license_name: entry.license_name,
    license_url:
      typeof entry.license_url === "string" && entry.license_url.startsWith("https://")
        ? entry.license_url
        : null,
  };
}

export function resolvePlayerIdentity(
  playerName: string,
  sourceAttribution?: string | null,
  photo?: PlayerPhotoMeta | null,
): ResolvedIdentityMedia {
  const trimmed = playerName.trim();
  const candidate = photo ?? lookupVerifiedPlayerPhoto(trimmed);
  const validPhoto = candidate && isSafeHttpsImageUrl(candidate.url) ? candidate : null;
  return {
    canonicalId: `player:${makeEntitySlug(trimmed)}`,
    entityType: "player",
    displayName: trimmed,
    shortCode: buildInitials(trimmed),
    country: null,
    isoCode: null,
    competition: null,
    imageUrl: validPhoto ? validPhoto.url : null,
    sourceAttribution: validPhoto ? validPhoto.source_name : (sourceAttribution ?? null),
    licenseNote: validPhoto
      ? `${validPhoto.license_name} · ${validPhoto.artist}`
      : "No licensed photograph available — neutral initials fallback",
    badgeClasses: null,
    isPlaceholder: false,
  };
}

export function resolveTournamentIdentity(
  tournamentName: string,
  sourceAttribution?: string | null,
): ResolvedIdentityMedia {
  const trimmed = tournamentName.trim();
  return {
    canonicalId: `tournament:${makeEntitySlug(trimmed)}`,
    entityType: "tournament",
    displayName: trimmed,
    shortCode: buildInitials(trimmed).slice(0, 3),
    country: null,
    isoCode: null,
    competition: null,
    imageUrl: null,
    sourceAttribution: sourceAttribution ?? null,
    licenseNote: "No licensed tournament logo available — neutral monogram fallback",
    badgeClasses: null,
    isPlaceholder: false,
  };
}
