# Testing the AI liver analysis and imaging CDSS on the web

This guide walks through the whole flow: CT images → AI analysis → radiologist review → signed report →
CDSS Milan check and alerts. It takes about 30 minutes, most of it waiting for the AI.

## What you test

1. A radiologist runs the AI on a CT. The AI finds the liver and the lesions, and measures each lesion's
   diameter, volume and liver segment.
2. The radiologist reviews the result: keeps, corrects or rejects each lesion and gives it a LI-RADS category.
3. The radiologist writes and signs the report, stating vascular invasion and extrahepatic spread.
4. The CDSS uses only that confirmed data: Milan "within" or "outside", a recommendation, and alerts.
   A doctor sees it on the patient's **Decision support** page.

## 1. Set up (once)

1. Pull the latest code.
2. Backend: `cd Backend`, then `venv\Scripts\python manage.py migrate`.
   This creates the new tables. The `.env` points at the team's shared Neon database, so **only one person
   runs it**. Check with the team first.
3. Start the backend with `venv\Scripts\python manage.py runserver`, and the frontend with
   `cd Frontend` and `npm run dev`.

## 2. Start the AI service

> **No Colab, or Colab not working?** Skip this step and use a simulated result instead (see the box in
> step 4). Everything after the AI run (review, report, CDSS, alerts) works the same.

The AI needs about 3 GB of free memory, more than most of our laptops have free. Run it on Google Colab
with a free GPU instead:

1. Open colab.research.google.com, create a **New notebook**, then choose
   **Runtime → Change runtime type → T4 GPU → Save**.
2. Run these cells one after another.

```python
# Cell 1: get the code and install (2–4 minutes)
!git clone https://github.com/Nayera5/HCIS_LiverLink.git
%cd HCIS_LiverLink/ai_service
!pip install -q -r requirements.txt
```

```python
# Cell 2: start the service with a secret key. The health line must say "device":"gpu"
import os, secrets, subprocess, time
!pkill -f "uvicorn app:app"  # stop a server from an earlier run: it would keep port 8100 and its old key
time.sleep(2)
os.environ['AI_SERVICE_KEY'] = KEY = secrets.token_urlsafe(24)
server = subprocess.Popen(['python', '-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', '8100'],
                          stdout=open('server.log', 'w'), stderr=subprocess.STDOUT)
time.sleep(15)
!curl -s -H "X-API-Key: {KEY}" http://127.0.0.1:8100/health
print('\nAI_SERVICE_KEY =', KEY)
```

```python
# Cell 3: public link
!wget -q https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -O cloudflared && chmod +x cloudflared
import re
!pkill -f cloudflared  # stop a tunnel from an earlier run
tunnel = subprocess.Popen(['./cloudflared', 'tunnel', '--url', 'http://127.0.0.1:8100', '--no-autoupdate'],
                          stdout=open('tunnel.log', 'w'), stderr=subprocess.STDOUT)
for _ in range(30):
    time.sleep(2)
    found = re.search(r'https://[-a-z0-9]+\.trycloudflare\.com', open('tunnel.log').read())
    if found:
        URL = found.group(0); print('AI_SERVICE_URL =', URL); break
else:
    print(open('tunnel.log').read()[-1500:])
```

```python
# Cell 4: check the link from outside (same answer as cell 2)
!curl -s -H "X-API-Key: {KEY}" {URL}/health
```

3. Put the two printed values in `Backend/.env`, save the file, and restart `runserver`:
   ```
   AI_SERVICE_URL=https://xxxx.trycloudflare.com
   AI_SERVICE_KEY=<key from cell 2>
   ```

**Notes about Colab:**
- Keep the Colab tab open while you test.
- A new Colab session has a **new link and key**. Run the cells again and update `.env` each time.
- Every run of cell 2 makes a new key, and every run of cell 3 a new link: after re-running them, copy both
  again. If cell 4 answers `Missing or wrong X-API-Key header`, an old server is still running: run cells 2–4
  again (they stop the old server and tunnel first).
- If a job fails, run `!tail -40 server.log` in a new cell to see why.
- Only send public test scans to Colab, never real patient scans.

## 3. Prepare a patient and the CT

You need three accounts: a **hepatologist**, a **radiologist** and a liver **patient**. The patient's
category must not be donor.

1. Give the hepatologist an appointment with the patient. Doctors only see patients they have an
   appointment with.
2. As the **hepatologist**, create an imaging order for the patient: **Imaging → New order**, CT service.
3. As the **radiologist**, open the order and click **Mark acquired**.
   Radiologists only see patients whose scans they acquired.
4. Load the test CT. HCC_002 is a public scan from the HCC-TACE-Seg dataset; ask for the zip. Run, in `Backend`:
   ```
   venv\Scripts\python manage.py load_test_ct <patient MRN> <path to HCC_002 zip or folder>
   ```
   It prints `Loaded 219 images into study …`.

   Why a command: the web upload refuses DICOM files whose Patient ID is not the patient's MRN. That is a
   safety check, and public scans carry their own IDs. The command writes the MRN into the stored copies,
   so use it **for test data only**. It also sets the scan date to today, because HCC_002 is from 1997 and
   the CDSS ignores imaging older than 90 days. Add `--keep-dates` to keep the original date.

   For real scans, use **Upload DICOM files** on the order page. You can select all files of a series at once.

## 4. Run and review the AI (as the radiologist)

> **Without the AI service:** instead of clicking **Run AI analysis**, run this in `Backend` after loading
> the CT, then refresh the order page:
>
> ```
> venv\Scripts\python manage.py simulate_ai_result <MRN>
> ```
>
> It saves a result with two lesions (34 mm in segment VII, 12 mm in IVa) on the patient's newest study,
> marked **SIMULATED** in the model version and the warnings. Choose your own lesions with
> `--lesion 62:VII` (repeat it for several) or use `--no-lesions`. No model runs, so the numbers do not
> come from the image, and there is no segmentation file to download. Continue with **Review** below.

Open the imaging order. Below **DICOM imaging** is the new panel **AI liver analysis and report**.

1. **Run.** The largest CT series is pre-selected. Click **Run AI analysis**. The status shows *queued*,
   then *running*, and the page checks every 15 seconds. With the T4 GPU a CT takes a few minutes.
   - While it runs, refreshing the page is safe.
   - If the backend restarted during a run, click **Check again**.
2. **Result.** You see the liver volume and a table of lesions: number, Couinaud segment, AI diameter and
   volume. **Download segmentation (DICOM SEG)** gives the outlines (liver = segment 1, lesion *n* = segment
   *n + 1*); it opens in 3D Slicer.
3. **Review AI result.** For each lesion:
   - choose **Keep AI value**, **Change diameter** (type the measured mm), or **Reject (not a lesion)**;
   - choose its **LI-RADS** category. **LR-5 and LR-TIV count as HCC** for Milan; a lesion left
     "Not classified" makes Milan *indeterminate*.

   You may correct the liver volume and add a note, then click **Save review**. **Reject whole result**
   needs a reason in the note.
4. **Report.** Fill in findings, impression, overall LI-RADS, **macrovascular invasion** and
   **extrahepatic spread**. Click **Save draft**, then **Sign report**.
   - Signing is refused while an AI result of the study is still unreviewed.
   - After signing, the report and the AI review are final and cannot be changed.

## 5. Check the CDSS (as the hepatologist)

Open the patient, then **Decision support**.

- **Imaging** panel: the reviewed analysis, the lesions used (rejected ones are left out), and the report.
- **Milan** card: *within* / *outside* / *indeterminate*, with an explanation per lesion and the
  recommendation.
- **Alerts** (also on the **CDSS alerts** page):
  - after the AI run: an info alert "AI liver analysis #N is waiting for radiologist review". It resolves
    when the radiologist reviews.
  - Milan outside: a warning "Outside Milan criteria: …", also sent as a notification to the care team.

## 6. Cases to try

| Do this | Expected Milan |
|---|---|
| AI finished, not reviewed yet | indeterminate, and the "waiting for review" alert |
| Reviewed, report not signed | indeterminate: "signed radiology report" missing |
| One LR-5 lesion ≤ 50 mm, invasion and spread **absent**, signed | **within** |
| Change that lesion's diameter to 55 mm | **outside** + warning alert |
| Two LR-5 lesions, one over 30 mm | **outside** |
| Four LR-5 lesions | **outside** |
| Invasion **present** | **outside** ("invasion or spread") |
| A kept lesion with no LI-RADS | indeterminate |
| All lesions LR-3 / LR-4 | not applicable (no HCC) |
| Reject the whole AI result | not used: indeterminate |
| Load the CT with `--keep-dates` (scan from 1997) | indeterminate: imaging too old |

Each review and each signature creates a new CDSS assessment, while the old one stays in the history.
Once a report is signed, the review and the report are final. To try another case, load a fresh study:
run `load_test_ct` again for another patient or order.

## 7. Donor volumetry: GRWR and remnant (as the radiologist, then the coordinator)

The AI also measures each Couinaud liver segment. For a living donor, the radiologist turns these into the
graft and remnant volumes, and the CDSS donor check uses them for **GRWR** and **remnant %**.

**Needs:** the AI service restarted with the latest `ai_service/` code (older results have no segment
volumes: then you type the volumes yourself), and `migrate` run for `ai_analysis` 0003.

1. **Set up a donor (coordinator).** Register or open a patient with category **Living donor**, fill in blood
   group, weight and height, and add them in the **Donors** tab of a transplant case (recipient with a weight).
2. **CT and AI (radiologist).** Same as steps 3–4 above, for the donor. A run on a donor is a
   *donor volumetry* run. Without the AI service:
   ```
   venv\Scripts\python manage.py simulate_ai_result <donor MRN> --liver-volume 1500
   ```
   (no lesions; right lobe V–VIII is 64% of the liver, left lobe II–IV 31%).
3. **Review** the AI result (accept, or edit the liver volume).
4. **Donor volumetry** appears under the reviewed analysis:
   - a table of the AI volume of each segment I–VIII;
   - **Confirm volumetry**: choose the graft type. Graft and remnant are pre-filled: the confirmed liver
     volume split in proportion to the segment volumes (segment I always stays with the donor). Change them
     if needed; graft + remnant must equal the liver volume within 2%. Click **Confirm volumetry**.
5. **Check (coordinator or doctor).** Transplant case → **Decision support** tab, or the donor's
   **Decision support** page: GRWR and Remnant now show pass / borderline / fail instead of indeterminate.

| Do this | Expected |
|---|---|
| Donor in a case, no confirmed volumetry | GRWR and Remnant indeterminate, info alert "Missing: confirmed volumetry" |
| Right lobe of 1500 mL (960 mL graft), recipient 70 kg | GRWR 1.37% **pass**, remnant 36% **pass** |
| Same graft, recipient 140 kg | GRWR 0.69% **borderline** (0.6–0.8) |
| Same graft, recipient 170 kg | GRWR 0.56% **fail** |
| Remnant under 30% of the liver | Remnant **fail** |
| Change the review (new liver volume) after confirming | split not used until you confirm it again |
| Scan older than 90 days | not used: "confirmed volumetry from the last 90 days" |

## Who can do what

- **Radiologist**: runs, reviews, confirms donor volumetry and signs, only for patients whose scans they acquired.
- **Hepatologist and surgeon**: read the AI results and the report. They cannot run, review or sign.
- **Patient and billing**: no access.
- Every run, review, report change and signature is recorded in the audit log.

## Known limits

- The AI outlines are not drawn on the web viewer yet: download the DICOM SEG to see them.
- HCC_002's CT series holds two scans (arterial and portal phase). The AI uses the first one; the web page
  has no choice of phase yet. The API accepts `acquisition_number`.
- Donor volumetry uses whole Couinaud segments: it does not model the middle hepatic vein or a custom
  resection plane. Correct the proposed volumes when the surgical plan differs.
