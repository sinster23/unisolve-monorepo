"use client";

import { useEffect, useState } from "react";
import { fetchPlatformSvg, getCachedSvg } from "@/lib/svg-cache";

export interface PlatformBadgeProps {
  platform: string;
  iconUrl?: string;
}

/**
 * Circular platform badge for Recent Activity and Submissions rows. Downloads the base SVG
 * once (cached in memory and localStorage), themes it monochrome via CSS mask, and falls back
 * to the platform's initial letter if unavailable or if fetching fails.
 */
export function PlatformBadge({ platform, iconUrl }: PlatformBadgeProps) {
  const [svg, setSvg] = useState<string | null>(() =>
    iconUrl ? (getCachedSvg(iconUrl) ?? null) : null,
  );

  useEffect(() => {
    if (!iconUrl) {
      setSvg(null);
      return;
    }
    const cached = getCachedSvg(iconUrl);
    if (cached !== undefined) {
      setSvg(cached);
      return;
    }
    let cancelled = false;
    void fetchPlatformSvg(iconUrl).then((result) => {
      if (!cancelled) setSvg(result);
    });
    return () => {
      cancelled = true;
    };
  }, [iconUrl]);

  const maskUrl = svg ? `url("data:image/svg+xml,${encodeURIComponent(svg)}")` : undefined;

  return (
    <span className="recent-row__badge" aria-hidden="true">
      {maskUrl ? (
        <span
          className="recent-row__icon"
          style={{ WebkitMaskImage: maskUrl, maskImage: maskUrl }}
        />
      ) : (
        platform.charAt(0).toUpperCase()
      )}
    </span>
  );
}
