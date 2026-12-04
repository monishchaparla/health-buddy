# Health Buddy plan

Live: https://health-buddy-web.vercel.app (web) and https://health-buddy-api.vercel.app (API, Neon Postgres).
Every push to `main` deploys both.

## Done before this pass

- Design system ([DESIGN.md](DESIGN.md)): steel thali direction, light and dark, English and Telugu.
- API (FastAPI): auth, family members with parental consent, food search, meal parsing (Gemini with a
  rules fallback), photo and barcode logging, day view, family overview, weekly coach with safety
  rules, Health Connect sync endpoint, data export and account deletion.
- Web app (Next.js 15 PWA): sign-in and sign-up with consent, today view, four-way meal logging,
  family, settings.
- Rules-parser eval: 84 labelled meals (60 basic, 24 held out).
- Deploy: Vercel for both apps, Postgres on Neon, schema created on API start, trusted client IP on
  Vercel, 409 on a duplicate sign-up race, kJ barcode test, demo seeder guard.

## Finished scope (this pass)

A product is "finished" here when every item below is live on the deploy, tested, and described
honestly in the README.

1. **Production fixes.** The food database (`data/foods.json`, git-ignored for licence reasons) is
   built during the Vercel build; before this, search and meal parsing returned 500 on the live site.
   Gemini calls must work on the live API (meal text, photo, coach).
2. **Onboarding.** After sign-up: your profile (so a target exists), then who else eats at home, then
   the first meal. Skippable, resumable.
3. **Redesign every screen** to the steel thali system, mobile first, desktop layout with a side rail
   and two columns: sign-in, sign-up, onboarding, today (week strip, meals by slot with one-tap
   "add" per slot), log (four methods, sticky save bar, quick examples, photo drop zone), family,
   settings. Real loading skeletons, empty states and error states with a retry. In-app dialogs
   instead of `confirm()`. WCAG AA: contrast, focus, labels, live regions, 44 px targets, reduced
   motion.
4. **Security.** Rate limits that hold across serverless instances (stored in the database): sign-in
   failures, sign-ups per IP, and Gemini calls per account (text, photo, coach refresh), so one
   account can't run up the AI bill. `npm audit` and `pip-audit` clean. Security review of auth,
   authorisation, input validation and health-data handling.
5. **Gemini eval.** Run the 84-meal eval through the live API with the real key and put the numbers
   next to the rules baseline.
6. **Android companion (Expo).** Code for the Health Connect companion (sign in, pick a member, read
   steps, sleep, active calories and heart rate, sync with an offline queue), with the sync logic
   unit-tested against the API contract. Building the APK needs either Android Studio + a JDK on this
   PC or an Expo (EAS) account; neither is set up, so the build itself waits on the owner.
7. **README** with honest status, the live URL and measured numbers.

## Out of scope

- Linking adult members to their own logins.
- iOS (HealthKit).
- Clinical features of any kind (the app stays non-medical by design).
