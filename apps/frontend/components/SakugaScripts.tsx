import Script from "next/script";

// Sakuga components are plain scripts (not modules) that each register a custom element.
// They share one effects canvas, so loading several costs one canvas and one animation loop.
const FILES = ["button", "tabs", "progress", "toast", "tooltip"] as const;

export default function SakugaScripts() {
  return (
    <>
      {FILES.map((name) => (
        <Script key={name} src={`/sakuga-vfx/${name}.js`} strategy="afterInteractive" />
      ))}
    </>
  );
}
