# Skin uploads: R2 layout and batch manifest

Instructions for the agent that converts MLBB skins and uploads them to R2.
Each upload batch must produce a manifest. The backend uses it to create or
update rows in the production `skins` table. Nothing reaches the database
without a manifest, and the app only shows skins that have a database row.

## 1. Names

- `hero` and `skin` are the display names, e.g. hero `Chang'e`, skin `Dragon Tamer`.
- Allowed characters: letters, digits, space, `_`, `-`, `'`, `.`.
  - At most 64 characters.
  - At least one letter or digit.
- **Slug** = the name with spaces, `'` and `.` removed:
  - `Dragon Tamer` → `DragonTamer`
  - `Chang'e` → `Change`
  - `X.Borg` → `XBorg`
  - Keep the original case.
- Reuse the exact existing spelling of a hero. Check `mlbb skins/manifest.json` first, e.g. `Kimmy`, never `kimmy` or `Kimmy `.
- A skin available on both platforms must have the **same** `hero` and `skin` names on `android` and `ios`.

## 2. R2 keys

The keys are exact and case-sensitive:

| What  | Key                                         |
|-------|---------------------------------------------|
| Zip   | `<platform>/zip/<HeroSlug>_<SkinSlug>.zip`    |
| Image | `<platform>/images/<HeroSlug>_<SkinSlug>.jpg` |

- `platform` is `android` or `ios`.
- Images may be `.jpg`, `.jpeg` or `.png`. Use one extension per skin.
- Inside each zip, the top-level folder is `<HeroSlug>_<SkinSlug>/`, as in the existing zips (e.g. `Kimmy_DragonTamer/Art/...`).
- Re-uploading a skin overwrites the same key. Still list it in the batch manifest, because the importer updates `files` and `bytes`.

## 3. Batch manifest

After each batch, write `manifests/batch-<YYYYMMDD-HHMM>.json`. It's a JSON array with one entry per zip uploaded in that batch:

```json
[
  {
    "platform": "ios",
    "hero": "Kimmy",
    "skin": "DragonTamer",
    "zip_key": "ios/zip/Kimmy_DragonTamer.zip",
    "image_key": "ios/images/Kimmy_DragonTamer.jpg",
    "files": 57,
    "bytes": 22194705,
    "source": "kimmy dragon tamer.zip"
  }
]
```

| Field       | Rule |
|-------------|------|
| `platform`  | `android` or `ios` |
| `hero`      | Display name (section 1) |
| `skin`      | Display name (section 1) |
| `zip_key`   | Exactly as in section 2 |
| `image_key` | Exactly as in section 2, or `null` if no image was uploaded |
| `files`     | Number of file entries in the zip, **excluding directories** |
| `bytes`     | Size of the zip object **as R2 reports it** after upload |
| `source`    | The original file name it was converted from (`""` if unknown) |

Also follow these rules:
- Only add an entry once the upload has succeeded. Never list a file that failed or was skipped.
- An image uploaded later for an existing skin gets its own entry: the same `platform`/`hero`/`skin`/`zip_key`, with the new `image_key`.
- Write valid JSON: no comments, no trailing commas.
- Also append the entries to `mlbb skins/manifest.json`, so that file stays the complete record.

## 4. Summary to print when done

- How many zips and images were uploaded, per platform.
- Skins uploaded without an image.
- Anything that failed to upload, with the reason.
- The path of the batch manifest file.

## 5. What the backend does with it

1. It checks that every `zip_key` and `image_key` exists in R2 and that `bytes` matches the object size.
2. It inserts new skins and, for skins that already exist, updates `files`, `bytes` and `image_key`. The match is on (`platform`, `hero`, `skin`).
3. It reports anything missing or mismatched instead of guessing.
