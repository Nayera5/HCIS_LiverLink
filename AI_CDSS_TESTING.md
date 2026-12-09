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

## Who can do what

- **Radiologist**: runs, reviews and signs, only for patients whose scans they acquired.
- **Hepatologist and surgeon**: read the AI results and the report. They cannot run, review or sign.
- **Patient and billing**: no access.
- Every run, review, report change and signature is recorded in the audit log.

## Known limits

- The AI outlines are not drawn on the web viewer yet: download the DICOM SEG to see them.
- HCC_002's CT series holds two scans (arterial and portal phase). The AI uses the first one; the web page
  has no choice of phase yet. The API accepts `acquisition_number`.
- Donor volumetry (graft and remnant volumes for the donor check) is not built yet.
