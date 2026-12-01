import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        obsidian: "#070b14",
        panel: "#0d1424",
        panelLight: "#131d33",
      },
    },
  },
  plugins: [],
};
export default config;
