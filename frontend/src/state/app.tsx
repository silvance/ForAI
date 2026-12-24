// Application-wide state: server status, the open case, pinned artifacts, theme, toasts.

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { ApiError, errorMessage, get, isOnTimer, onTimer } from "../api/client";
import type { CaseInfo, CaseListItem, IndexStatus, Status } from "../api/types";
import { readOwned, writeOwned } from "../lib/storage";
import { applyTheme, loadTheme, saveTheme, type ThemeChoice } from "../lib/theme";
import { useSession } from "./session";

export interface Toast {
  id: number;
  kind: "info" | "error" | "ok";
  text: string;
}

export interface AppState {
  status: Status | null;
  statusError: string | null;
  refreshStatus: () => Promise<void>;
  cases: CaseListItem[];
  refreshCases: () => Promise<void>;
  caseUuid: string | null;
  currentCase: CaseInfo | null;
  caseError: string | null;
  openCase: (uuid: string | null) => void;
  refreshCase: () => Promise<void>;
  readOnly: boolean;
  indexStatus: IndexStatus | null;
  refreshIndex: () => Promise<void>;
  pinned: number[];
  togglePin: (artifactId: number) => void;
  clearPins: () => void;
  theme: ThemeChoice;
  setTheme: (choice: ThemeChoice) => void;
  toasts: Toast[];
  notify: (text: string, kind?: Toast["kind"]) => void;
  notifyError: (err: unknown) => void;
}

const AppContext = createContext<AppState | null>(null);

const CASE_KEY = "forai.case";
const STATUS_INTERVAL_MS = 10_000;
export const MAX_PINS = 20;

export function useApp(): AppState {
  const value = useContext(AppContext);
  if (!value) throw new Error("useApp must be used inside <AppProvider>");
  return value;
}

export function AppProvider({ children }: { children: ReactNode }) {
  // Fixed for as long as this is on the page: another account gets a new AppProvider.
  const owner = useSession().account?.id ?? null;
  const [status, setStatus] = useState<Status | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [cases, setCases] = useState<CaseListItem[]>([]);
  const [caseUuid, setCaseUuid] = useState<string | null>(() => readOwned<string | null>(CASE_KEY, owner, null));
  const [currentCase, setCurrentCase] = useState<CaseInfo | null>(null);
  const [caseError, setCaseError] = useState<string | null>(null);
  const [indexStatus, setIndexStatus] = useState<IndexStatus | null>(null);
  const [pinned, setPinned] = useState<number[]>([]);
  const [theme, setThemeState] = useState<ThemeChoice>(() => loadTheme());
  const [toasts, setToasts] = useState<Toast[]>([]);
  const toastId = useRef(0);
  const caseRef = useRef(caseUuid);
  caseRef.current = caseUuid;

  const notify = useCallback((text: string, kind: Toast["kind"] = "info") => {
    toastId.current += 1;
    const id = toastId.current;
    setToasts((current) => [...current.slice(-3), { id, kind, text }]);
    window.setTimeout(
      () => setToasts((current) => current.filter((toast) => toast.id !== id)),
      kind === "error" ? 9000 : 4500,
    );
  }, []);

  const notifyError = useCallback(
    (err: unknown) => {
      if (err instanceof DOMException && err.name === "AbortError") return;
      const suffix =
        err instanceof ApiError && err.examinerRequired ? " Set the examiner profile in Settings." : "";
      notify(errorMessage(err) + suffix, "error");
    },
    [notify],
  );

  const refreshIndex = useCallback(async () => {
    const uuid = caseRef.current;
    if (!uuid) {
      setIndexStatus(null);
      return;
    }
    try {
      const value = await get<IndexStatus>(`/api/cases/${uuid}/index`);
      if (caseRef.current === uuid) setIndexStatus(value);
    } catch {
      if (caseRef.current === uuid) setIndexStatus(null);
    }
  }, []);

  const refreshStatus = useCallback(async () => {
    const timed = isOnTimer();
    try {
      setStatus(await get<Status>("/api/status"));
      setStatusError(null);
    } catch (err) {
      setStatusError(errorMessage(err));
    }
    await (timed ? onTimer(refreshIndex) : refreshIndex());
  }, [refreshIndex]);

  const refreshCases = useCallback(async () => {
    try {
      const data = await get<{ cases: CaseListItem[] }>("/api/cases");
      setCases(data.cases);
    } catch {
      // The status bar already reports an unreachable server.
    }
  }, []);

  const refreshCase = useCallback(async () => {
    const uuid = caseRef.current;
    if (!uuid) {
      setCurrentCase(null);
      setCaseError(null);
      return;
    }
    try {
      const info = await get<CaseInfo>(`/api/cases/${uuid}`);
      if (caseRef.current === uuid) {
        setCurrentCase(info);
        setCaseError(null);
      }
    } catch (err) {
      if (caseRef.current !== uuid) return;
      setCurrentCase(null);
      if (err instanceof ApiError && err.status === 404) {
        // The stored case no longer exists (deleted, or a different data directory).
        setCaseUuid(null);
        writeOwned(CASE_KEY, owner, null);
        setCaseError(null);
      } else {
        setCaseError(errorMessage(err));
      }
    }
  }, [owner]);

  const openCase = useCallback((uuid: string | null) => {
    caseRef.current = uuid;
    setCaseUuid(uuid);
    setCurrentCase(null);
    setIndexStatus(null);
    writeOwned(CASE_KEY, owner, uuid);
  }, [owner]);

  useEffect(() => {
    setPinned(caseUuid ? readOwned<number[]>(`forai.pins.${caseUuid}`, owner, []) : []);
    void refreshCase();
    void refreshIndex();
  }, [caseUuid, owner, refreshCase, refreshIndex]);

  useEffect(() => {
    void refreshStatus();
    void refreshCases();
    const timer = window.setInterval(() => onTimer(() => void refreshStatus()), STATUS_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [refreshStatus, refreshCases]);

  useEffect(() => {
    applyTheme(theme);
    if (theme !== "system" || typeof window.matchMedia !== "function") return;
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => applyTheme("system");
    media.addEventListener?.("change", onChange);
    return () => media.removeEventListener?.("change", onChange);
  }, [theme]);

  const setTheme = useCallback((choice: ThemeChoice) => {
    saveTheme(choice);
    setThemeState(choice);
  }, []);

  const togglePin = useCallback(
    (artifactId: number) => {
      const uuid = caseRef.current;
      if (!uuid) return;
      setPinned((current) => {
        let next: number[];
        if (current.includes(artifactId)) next = current.filter((id) => id !== artifactId);
        else if (current.length >= MAX_PINS) {
          notify(`At most ${MAX_PINS} records can be pinned for one question.`, "error");
          return current;
        } else next = [...current, artifactId];
        writeOwned(`forai.pins.${uuid}`, owner, next);
        return next;
      });
    },
    [notify, owner],
  );

  const clearPins = useCallback(() => {
    const uuid = caseRef.current;
    if (uuid) writeOwned(`forai.pins.${uuid}`, owner, []);
    setPinned([]);
  }, [owner]);

  const value = useMemo<AppState>(
    () => ({
      status,
      statusError,
      refreshStatus,
      cases,
      refreshCases,
      caseUuid,
      currentCase,
      caseError,
      openCase,
      refreshCase,
      readOnly: currentCase?.status === "archived",
      indexStatus,
      refreshIndex,
      pinned,
      togglePin,
      clearPins,
      theme,
      setTheme,
      toasts,
      notify,
      notifyError,
    }),
    [
      status,
      statusError,
      refreshStatus,
      cases,
      refreshCases,
      caseUuid,
      currentCase,
      caseError,
      openCase,
      refreshCase,
      indexStatus,
      refreshIndex,
      pinned,
      togglePin,
      clearPins,
      theme,
      setTheme,
      toasts,
      notify,
      notifyError,
    ],
  );

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}
