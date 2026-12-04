# Health Buddy plan

## Done

- Design system ([DESIGN.md](DESIGN.md)): steel thali direction, light and dark, English and Telugu.
- API (FastAPI + SQLite): auth, family members with parental consent, food search, meal parsing
  (Gemini with a rules fallback), photo and barcode logging, day view, family overview, weekly coach
  with safety rules, Health Connect sync endpoint, data export and account deletion. 42 tests pass.
- Web app (Next.js 15 PWA): sign-in and sign-up with consent, today view, four-way meal logging,
  family, settings. Checked in the browser; `npm run build` passes.
- Parser eval: 84 labelled meals (60 basic, 24 held out), rules baseline scored. Numbers are in the README.

## Next milestones

1. **Gemini eval.** Needs a valid Google AI Studio key (starts with `AIza`) in `api/.env`; the
   current key is rejected. Then run `python -m evals.run --engine gemini` and add the numbers to
   the README table.
2. **Android companion (Expo).** Needs Android Studio, a JDK and adb, which aren't installed yet.
   Reads steps, sleep, active calories and heart rate from Health Connect and posts them to
   `/sync/health-connect`. The design is in the README.
3. **Deploy.** Host the API and web app, move from SQLite to Postgres, and run the API behind one
   trusted proxy so login throttling sees real client IPs.
4. **Small follow-ups from the code audit.** Use the browser's local date everywhere the server
   still defaults to its own clock, return 409 instead of 500 on a duplicate sign-up race, add tests
   for the barcode kJ conversion, and stop the demo seeder from deleting a non-example account.
