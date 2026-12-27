import { useEffect, useState } from "react";
import { Trophy } from "lucide-react";
import {
  resolvePlayerIdentity,
  resolveTeamIdentity,
  resolveTournamentIdentity,
} from "../services/cricketIdentity";
import type { PlayerPhotoMeta } from "../types/api";

type BadgeSize = "sm" | "md" | "lg";

const SIZE_CLASSES: Record<BadgeSize, string> = {
  sm: "h-7 w-7 text-[10px]",
  md: "h-8 w-8 text-[11px]",
  lg: "h-11 w-11 text-xs",
};

export function TeamIdentityBadge({
  team,
  category,
  sourceAttribution,
  size = "md",
}: {
  team: {
    name: string;
    short_name?: string | null;
    logo_url?: string | null;
    is_placeholder?: boolean;
    entity_type?: string | null;
    country?: string | null;
    logo_source?: string | null;
    logo_license_note?: string | null;
  };
  category?: string | null;
  sourceAttribution?: string | null;
  size?: BadgeSize;
}) {
  const [failed, setFailed] = useState(false);
  const identity = resolveTeamIdentity(team, { category, sourceAttribution });
  const dim = SIZE_CLASSES[size];

  useEffect(() => {
    setFailed(false);
  }, [identity.imageUrl]);

  if (identity.imageUrl && !failed) {
    return (
      <img
        src={identity.imageUrl}
        alt={`${identity.displayName} ${identity.entityType === "national_team" ? "emblem" : "logo"}`}
        title={identity.sourceAttribution ? `${identity.displayName} (${identity.sourceAttribution})` : identity.displayName}
        className={`${dim} aspect-square shrink-0 rounded-xl border border-kb-blue-soft/20 bg-kb-bg/60 object-contain p-0.5`}
        loading="lazy"
        onError={() => setFailed(true)}
      />
    );
  }

  return (
    <span
      role="img"
      aria-label={`${identity.displayName} ${identity.entityType === "franchise_team" ? "franchise badge" : "monogram"}`}
      title={
        identity.licenseNote
          ? `${identity.displayName} · ${identity.licenseNote}`
          : identity.country
            ? `${identity.displayName} · ${identity.country}`
            : identity.displayName
      }
      data-team-badge={identity.canonicalId}
      className={`${dim} inline-flex aspect-square shrink-0 items-center justify-center rounded-xl border font-bold tracking-tight ${
        identity.isPlaceholder
          ? "border-dashed border-slate-400/30 bg-slate-500/10 text-slate-400"
          : identity.badgeClasses
            ? identity.badgeClasses
            : identity.entityType === "national_team"
              ? "border-kb-blue/35 bg-kb-blue/15 text-kb-blue-soft"
              : identity.entityType === "franchise_team"
                ? "border-kb-purple/35 bg-kb-purple/15 text-white"
                : "border-kb-blue-soft/25 bg-kb-surface/80 text-kb-blue-soft"
      }`}
    >
      {identity.isoCode && identity.entityType === "national_team"
        ? identity.isoCode
        : identity.shortCode}
    </span>
  );
}

export function PlayerAvatar({
  name,
  sourceAttribution,
  photo,
  size = "md",
}: {
  name: string;
  sourceAttribution?: string | null;
  photo?: PlayerPhotoMeta | null;
  size?: BadgeSize;
}) {
  const [failed, setFailed] = useState(false);
  const identity = resolvePlayerIdentity(name, sourceAttribution, photo);
  const dim = SIZE_CLASSES[size];

  if (identity.imageUrl && !failed) {
    return (
      <img
        src={identity.imageUrl}
        alt={`${identity.displayName} portrait`}
        title={identity.licenseNote ? `${identity.displayName} · ${identity.licenseNote} (${identity.sourceAttribution ?? ""})` : identity.displayName}
        className={`${dim} aspect-square shrink-0 rounded-full border border-kb-purple/40 bg-kb-bg/60 object-cover object-top`}
        loading="lazy"
        onError={() => setFailed(true)}
      />
    );
  }

  return (
    <span
      role="img"
      aria-label={`${identity.displayName} initials avatar (no photograph available)`}
      title={identity.displayName}
      className={`${dim} inline-flex aspect-square shrink-0 items-center justify-center rounded-full border border-kb-purple/35 bg-gradient-to-br from-kb-purple/25 to-kb-blue/20 font-semibold text-kb-blue-soft`}
    >
      {identity.shortCode.slice(0, 2)}
    </span>
  );
}

export function TournamentBadge({
  name,
  sourceAttribution,
  size = "sm",
}: {
  name: string;
  sourceAttribution?: string | null;
  size?: BadgeSize;
}) {
  const identity = resolveTournamentIdentity(name, sourceAttribution);
  const dim = SIZE_CLASSES[size];
  return (
    <span
      role="img"
      aria-label={`${identity.displayName} competition icon`}
      title={identity.displayName}
      className={`${dim} inline-flex aspect-square shrink-0 items-center justify-center rounded-xl border border-kb-blue-soft/20 bg-kb-surface/70 text-kb-purple`}
    >
      <Trophy className="h-3.5 w-3.5" aria-hidden="true" />
    </span>
  );
}
