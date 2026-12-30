"use client";

/**
 * Opens the dataset document viewer from any child of ChatWorkspace
 * (markdown citations, structured dataset tool cards, ...). Keeping this in a
 * context avoids threading the callback through the whole timeline tree.
 */

import { createContext, useContext } from "react";

export type OpenDatasetCitationTarget = {
  filename: string;
  folderPath?: string;
  page: number;
  messageId?: string;
  documentId?: string;
  datasetId?: string;
  /** Most relevant passage: highlighted in the viewer. */
  excerpt?: string;
};

export type OpenDatasetCitation = (target: OpenDatasetCitationTarget) => void;

const DatasetCitationContext = createContext<OpenDatasetCitation | null>(null);

export const DatasetCitationProvider = DatasetCitationContext.Provider;

export function useOpenDatasetCitation(): OpenDatasetCitation | null {
  return useContext(DatasetCitationContext);
}
