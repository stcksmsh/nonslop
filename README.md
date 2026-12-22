# site

Logo (`logo.svg`, `logo-dark.svg`, `logo-mark.svg`, `favicon.svg`) and one-page site (`index.html`, `style.css`, `intro.js`) with its link preview image (`og.png`). Static, no build step, no external requests. Light and dark follow the system setting; the opening animation is skipped with JavaScript off or with reduced motion.

Preview: `python3 -m http.server -d site`, then open port 8000 on localhost.

Deployed from the `website` branch by `.github/workflows/deploy-website.yml`. The "Numbers" slot waits for the 1.0 smoke run.
