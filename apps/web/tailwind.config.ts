import type { Config } from "tailwindcss";

// SignalScout tokens: a cool field-notebook grey, deep slate ink, and colour reserved for
// meaning: teal = a signal we want, slate-blue = integrates with us, red = disqualifies,
// highlighter yellow = the exact evidence text.
const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        mist: "#EDF0EF",
        paper: "#FFFFFF",
        ink: { DEFAULT: "#172026", soft: "#3B474D", muted: "#64737A" },
        rule: "#D3DBD9",
        target: { DEFAULT: "#0F766E", wash: "#E1F2EF" },
        integrates: { DEFAULT: "#3A5BA0", wash: "#E6ECF7" },
        disqualify: { DEFAULT: "#B42318", wash: "#FBE9E7" },
        marker: "#FCE588",
        fresh: "#9A6700",
      },
      fontFamily: {
        sans: ["var(--font-sans)", "system-ui", "sans-serif"],
        mono: ["var(--font-mono)", "ui-monospace", "monospace"],
      },
      fontSize: {
        // modular scale (1.2) from a 15px base
        xs: ["0.75rem", "1.1rem"],
        sm: ["0.8125rem", "1.25rem"],
        base: ["0.9375rem", "1.45rem"],
        lg: ["1.125rem", "1.6rem"],
        xl: ["1.35rem", "1.8rem"],
        "2xl": ["1.62rem", "2rem"],
        "3xl": ["2.33rem", "2.6rem"],
      },
    },
  },
  plugins: [],
};

export default config;
