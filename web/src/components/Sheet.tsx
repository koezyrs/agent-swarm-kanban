import React, { createContext, useCallback, useContext, useRef } from "react";
import { X } from "lucide-react";
import { useBodyScrollLock, useEscape } from "../hooks";
import { T } from "../i18n";

const SheetCloseContext = createContext<() => void>(() => {});

/** Close the surrounding sheet, asking first when it holds unsaved input. */
export function useSheetClose(): () => void {
  return useContext(SheetCloseContext);
}

export const SheetCloseButton: React.FC = () => {
  const close = useSheetClose();
  return (
    <button type="button" className="btn btn-ghost btn-icon" onClick={close} aria-label={T.close}>
      <X size={17} />
    </button>
  );
};

interface SheetProps {
  /** "drawer": side panel on desktop, bottom sheet on mobile. "modal": centered card. */
  kind?: "drawer" | "modal";
  onClose: () => void;
  /** When true, closing by backdrop, Escape or the X button asks for confirmation. */
  dirty?: boolean;
  label?: string;
  panelStyle?: React.CSSProperties;
  children: React.ReactNode;
}

/**
 * Shared overlay for the drawer and every editor modal: Escape and backdrop close,
 * a confirm before dropping typed input, and a locked page scroll behind it.
 */
export const Sheet: React.FC<SheetProps> = ({
  kind = "modal",
  onClose,
  dirty = false,
  label,
  panelStyle,
  children,
}) => {
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const pressStartedOnBackdrop = useRef(false);

  const requestClose = useCallback(() => {
    if (dirtyRef.current && !window.confirm(T.discardConfirm)) return;
    onClose();
  }, [onClose]);

  useEscape(true, requestClose);
  useBodyScrollLock(true);

  const backdropCls = kind === "drawer" ? "drawer-backdrop" : "modal-backdrop";
  const panelCls = kind === "drawer" ? "drawer-panel" : "modal-card";

  return (
    <SheetCloseContext.Provider value={requestClose}>
      <div
        className={backdropCls}
        onPointerDown={(e) => {
          pressStartedOnBackdrop.current = e.target === e.currentTarget;
        }}
        onClick={(e) => {
          // Only a press that both starts and ends on the backdrop closes the sheet,
          // so selecting text inside and releasing outside does not lose the form.
          if (e.target === e.currentTarget && pressStartedOnBackdrop.current) requestClose();
          pressStartedOnBackdrop.current = false;
        }}
      >
        <div className={panelCls} style={panelStyle} role="dialog" aria-modal="true" aria-label={label}>
          {children}
        </div>
      </div>
    </SheetCloseContext.Provider>
  );
};
