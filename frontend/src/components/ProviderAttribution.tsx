interface ProviderAttributionProps {
  provider?: string | null;
  attribution?: string | null;
  className?: string;
}

export function ProviderAttribution({
  provider,
  attribution,
  className,
}: ProviderAttributionProps) {
  const isSportScore =
    provider === "sportscore" ||
    Boolean(attribution && attribution.toLowerCase().includes("sportscore"));

  if (isSportScore) {
    return (
      <a
        href="https://sportscore.com/"
        target="_blank"
        rel="noopener noreferrer"
        className={className ?? "underline decoration-slate-500/70 underline-offset-2 hover:text-white"}
      >
        Powered by SportScore
      </a>
    );
  }

  return <span className={className}>{attribution ?? "Data powered by CricketData.org"}</span>;
}
