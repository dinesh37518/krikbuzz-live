import { BrandLogo } from "./BrandLogo";

export function BrandFooter() {
  return (
    <footer className="mt-auto border-t border-kb-blue-soft/10 bg-kb-bg/70">
      <div className="mx-auto flex w-full max-w-7xl flex-col items-center justify-between gap-3 px-4 py-5 text-[11px] text-slate-400 sm:flex-row sm:px-6">
        <BrandLogo variant="mark" size="sm" showTagline />
        <p className="text-center sm:text-right">
          Data powered by CricketData.org · Verified match records only
        </p>
      </div>
    </footer>
  );
}
