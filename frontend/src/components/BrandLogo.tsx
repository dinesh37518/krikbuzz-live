import { useState } from "react";

type BrandLogoVariant = "mark" | "compact" | "full";
type BrandLogoSize = "sm" | "md" | "lg" | "xl";
type BrandLogoTheme = "dark" | "light";

const MARK_SIZE_CLASSES: Record<BrandLogoSize, string> = {
  sm: "h-7 w-7",
  md: "h-9 w-9",
  lg: "h-12 w-12",
  xl: "h-16 w-16",
};

const COMPACT_SIZE_CLASSES: Record<BrandLogoSize, string> = {
  sm: "h-8",
  md: "h-10",
  lg: "h-12",
  xl: "h-14",
};

const FULL_SIZE_CLASSES: Record<BrandLogoSize, string> = {
  sm: "h-12",
  md: "h-16 sm:h-20",
  lg: "h-24 sm:h-32",
  xl: "h-28 sm:h-36",
};

export function BrandLogo({
  variant = "mark",
  size = "md",
  theme = "dark",
  transparent = false,
  showWordmark = true,
  showTagline = false,
  className = "",
}: {
  variant?: BrandLogoVariant;
  size?: BrandLogoSize;
  theme?: BrandLogoTheme;
  transparent?: boolean;
  showWordmark?: boolean;
  showTagline?: boolean;
  className?: string;
}) {
  const [imageFailed, setImageFailed] = useState(false);

  if (variant === "full" && !imageFailed) {
    return (
      <span className={`inline-flex flex-col items-start ${className}`}>
        <img
          src="/krikbuzz-live-banner.png"
          alt="Krikbuzz Live — Feel the Cricket. Live the Moment."
          className={`${FULL_SIZE_CLASSES[size]} w-auto max-w-full rounded-2xl object-contain shadow-lg shadow-kb-purple/20 ring-1 ring-kb-blue-soft/20`}
          decoding="async"
          onError={() => setImageFailed(true)}
        />
      </span>
    );
  }

  if (variant === "compact" && !imageFailed) {
    return (
      <span className={`inline-flex items-center ${className}`}>
        <img
          src="/krikbuzz-live-banner.png"
          alt="Krikbuzz Live"
          className={`${COMPACT_SIZE_CLASSES[size]} w-auto max-w-full rounded-lg object-contain ring-1 ring-kb-blue-soft/20`}
          decoding="async"
          onError={() => setImageFailed(true)}
        />
      </span>
    );
  }

  const markSrc = "/krikbuzz-live-mark.png";
  const krikColor = theme === "light" ? "text-slate-900" : "text-white";
  const buzzColor =
    theme === "light"
      ? "text-sky-600"
      : "bg-gradient-to-b from-cyan-300 via-sky-400 to-sky-600 bg-clip-text text-transparent";

  return (
    <span className={`inline-flex items-center gap-2.5 ${className}`}>
      {!imageFailed && (
        <img
          src={markSrc}
          alt={showWordmark ? "" : "Krikbuzz Live"}
          aria-hidden={showWordmark ? true : undefined}
          data-transparent={transparent ? "true" : undefined}
          className={`${MARK_SIZE_CLASSES[size]} aspect-square shrink-0 rounded-xl object-cover ring-1 ring-kb-blue-soft/25`}
          decoding="async"
          onError={() => setImageFailed(true)}
        />
      )}
      {showWordmark && (
        <span className="inline-flex flex-col leading-none">
          <span className="inline-flex items-center gap-1.5 text-lg font-black italic tracking-tight">
            <span>
              <span className={krikColor}>Krik</span>
              <span className={buzzColor}>buzz</span>
            </span>
            <span className="inline-flex items-center gap-0.5 rounded-md bg-gradient-to-r from-fuchsia-600 to-violet-700 px-1.5 py-0.5 text-[11px] font-extrabold not-italic text-white">
              Live
              <span aria-hidden="true" className="text-[8px]">&#9654;</span>
            </span>
          </span>
          {showTagline && (
            <span className="mt-0.5 text-[10px] font-medium tracking-wide text-kb-blue-soft/80">
              Feel the Cricket. Live the Moment.
            </span>
          )}
        </span>
      )}
    </span>
  );
}
