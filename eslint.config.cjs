const eslint = require("@eslint/js");
const tseslint = require("typescript-eslint");

const { FlatCompat } = require("@eslint/eslintrc");
const js = require("@eslint/js");

const compat = new FlatCompat({
    baseDirectory: __dirname,                  // optional; default: process.cwd()
    resolvePluginsRelativeTo: __dirname,       // optional
    recommendedConfig: js.configs.recommended, // optional unless using "eslint:recommended"
    allConfig: js.configs.all,                 // optional unless using "eslint:all"
});

module.exports = tseslint.config(
  {
    ignores: [
      "**/static/assets/**",
      "**/dist/**",
      "**/build/**",
      "**/node_modules/**",
      // Linted by its own config (npm run lint), which CI runs.
      "data-explorer/frontend/**",
      // Generated copies (tooling/deploy/gen_jupyter_files.py); the source is linted.
      "deploy/base/jupyter/files/**",
      // tooling/deploy/gen_chat_files.py: frame-location.js plus open-webui's viewer-fill.js.
      "deploy/base/launchpad-frame-location/open-webui-loader.js",
    ],
  },
  eslint.configs.recommended,
  ...tseslint.configs.recommended,
  ...compat.extends("next/core-web-vitals"),
  {
    rules: {
      "react/react-in-jsx-scope": "off",
      "react/jsx-uses-react": "off"
    }
  },
  {
    files: ["ansible/roles/jupyter/files/code-server-scout/**/*.js"],
    rules: {
      "@typescript-eslint/no-require-imports": "off"
    }
  }
);

