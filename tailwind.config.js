/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ["./src/openboard/web/templates/**/*.html"],
  theme: {
    extend: {
      colors: {
        primary: { DEFAULT: "#1E40AF", light: "#3B82F6", dark: "#1E3A8A" },
        accent: { DEFAULT: "#F59E0B", light: "#FBBF24" },
        surface: { DEFAULT: "#F8FAFC", card: "#FFFFFF", border: "#E2E8F0" },
      },
      fontFamily: {
        sans: ["Fira Sans", "Segoe UI", "system-ui", "sans-serif"],
        mono: ["Fira Code", "Consolas", "monospace"],
      },
    },
  },
  plugins: [],
};
