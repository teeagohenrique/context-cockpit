/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        canvas: "#0b0d14",
        panel: "#121520",
        panelHover: "#181d2c",
        borderSubtle: "#22273a",
      },
    },
  },
  plugins: [],
};
