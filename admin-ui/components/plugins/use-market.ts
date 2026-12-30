/**
 * State of the marketplaces: followed catalogs, their refresh and the logos.
 *
 * Shows the cached catalogs at once and reads them again in the background when one
 * is missing or older than a day. Logos are asked for lazily, only once per visit.
 * Marketplaces are for super-admins: with `enabled` false nothing is requested.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { pluginsApi, type MarketView } from "./api";
import { isStale } from "./logic";

/** Names per request, below the backend limit (`icons.MAX_PER_CALL`). */
const BATCH = 24;

export function useMarket(enabled: boolean) {
  /** Null until the cached list arrives. */
  const [markets, setMarkets] = useState<MarketView[] | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  /** Logos by `<marketplace>/<name>`, or by plugin id for installed plugins. */
  const [icons, setIcons] = useState<Record<string, string>>({});
  const asked = useRef(new Set<string>());

  /** Null when the call itself failed; a single failed catalog is in its `error`. */
  const refresh = useCallback(async () => {
    setRefreshing(true);
    try {
      const list = await pluginsApi.refreshMarkets();
      setMarkets(list);
      return list;
    } catch {
      return null;
    } finally {
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    if (!enabled) return;
    let live = true;
    pluginsApi.markets().then(
      (list) => {
        if (!live) return;
        setMarkets(list);
        if (isStale(list)) void refresh();
      },
      () => live && setMarkets([]),
    );
    return () => {
      live = false;
    };
  }, [enabled, refresh]);

  /** Asks for logos not asked before; `market/name` keys, or ids of installed plugins. */
  const requestIcons = useCallback((keys: string[]) => {
    const groups = new Map<string, string[]>();
    for (const key of keys) {
      if (asked.current.has(key)) continue;
      asked.current.add(key);
      const slash = key.indexOf("/");
      const market = slash < 0 ? "" : key.slice(0, slash);
      groups.set(market, [...(groups.get(market) ?? []), key.slice(slash + 1)]);
    }
    for (const [market, names] of groups) {
      for (let i = 0; i < names.length; i += BATCH) {
        pluginsApi.icons(names.slice(i, i + BATCH), market || undefined).then(
          (found) => setIcons((prev) => ({ ...prev, ...Object.fromEntries(Object.entries(found).map(([n, url]) => [market ? `${market}/${n}` : n, url])) })),
          () => undefined, // decoration: the lettered tiles stay
        );
      }
    }
  }, []);

  return { markets, setMarkets, refreshing, refresh, icons, requestIcons };
}
