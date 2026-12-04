// Typings for the Sakuga VFX custom elements (https://github.com/finktheartist/sakuga-vfx, MIT).
import type { DetailedHTMLProps, HTMLAttributes } from "react";

type Base = DetailedHTMLProps<HTMLAttributes<HTMLElement>, HTMLElement>;

declare module "react" {
  namespace JSX {
    interface IntrinsicElements {
      "sakuga-button": Base & { variant?: "secondary"; type?: "button" | "submit"; disabled?: boolean };
      "sakuga-tabs": Base & { label?: string; selected?: number };
      "sakuga-progress": Base & { label?: string; value?: number; demo?: boolean };
      "sakuga-toast": Base & { duration?: number; message?: string };
      "sakuga-tooltip": Base & { text?: string; label?: string };
    }
  }
}

export interface SakugaButtonElement extends HTMLElement {
  done(ms?: number): void;
  impact(): void;
  disabled: boolean;
}
export interface SakugaTabsElement extends HTMLElement {
  selected: number;
  readonly value: string;
}
export interface SakugaProgressElement extends HTMLElement {
  set(value: number, immediate?: boolean): void;
  reset(): void;
}
export interface SakugaToastElement extends HTMLElement {
  show(message?: string): void;
  hide(): void;
  readonly open: boolean;
}
