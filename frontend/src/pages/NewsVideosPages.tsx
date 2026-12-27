import { useEffect, useState } from "react";
import { Film, Newspaper } from "lucide-react";
import { fetchPlatformNews, fetchPlatformVideos } from "../services/api";
import type { HonestUnavailableResponse } from "../types/api";

export function NewsPage() {
  const [data, setData] = useState<HonestUnavailableResponse | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    fetchPlatformNews(controller.signal)
      .then((res) => setData(res))
      .catch(() => setData(null))
      .finally(() => setLoading(false));
    return () => controller.abort();
  }, []);

  return (
    <main className="mx-auto w-full max-w-4xl space-y-6 px-4 py-10 sm:px-6">
      <section className="glass-panel space-y-3 rounded-3xl p-6 sm:p-8">
        <p className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft">
          <Newspaper className="h-3.5 w-3.5 text-kb-purple" />
          Cricket News
        </p>
        <h1 className="text-2xl font-bold text-white sm:text-3xl">News &amp; Editorial</h1>
        {loading ? (
          <p className="text-xs text-slate-400">Checking licensed news feeds...</p>
        ) : (
          <div className="rounded-2xl border border-kb-blue-soft/20 bg-kb-bg/60 p-5 text-sm text-slate-200">
            {data?.reason ?? "No licensed news feed is connected."}
          </div>
        )}
        <p className="text-xs text-slate-400">
          When a licensed publisher API is connected, Krikbuzz Live will show headlines with source attribution and links to original articles without copying full content.
        </p>
      </section>
    </main>
  );
}

export function VideosPage() {
  const [data, setData] = useState<HonestUnavailableResponse | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    const controller = new AbortController();
    fetchPlatformVideos(controller.signal)
      .then((res) => setData(res))
      .catch(() => setData(null))
      .finally(() => setLoading(false));
    return () => controller.abort();
  }, []);

  return (
    <main className="mx-auto w-full max-w-4xl space-y-6 px-4 py-10 sm:px-6">
      <section className="glass-panel space-y-3 rounded-3xl p-6 sm:p-8">
        <p className="inline-flex items-center gap-1.5 text-xs font-medium text-kb-blue-soft">
          <Film className="h-3.5 w-3.5 text-kb-purple" />
          Cricket Videos
        </p>
        <h1 className="text-2xl font-bold text-white sm:text-3xl">Highlights &amp; Videos</h1>
        {loading ? (
          <p className="text-xs text-slate-400">Checking licensed video feeds...</p>
        ) : (
          <div className="rounded-2xl border border-kb-blue-soft/20 bg-kb-bg/60 p-5 text-sm text-slate-200">
            {data?.reason ?? "No licensed video feed is connected."}
          </div>
        )}
        <p className="text-xs text-slate-400">
          Krikbuzz Live never downloads or redistributes copyrighted video clips.
        </p>
      </section>
    </main>
  );
}
