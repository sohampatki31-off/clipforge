# Shorts Uploader: start here

This tool takes **videos you already have** (for example the Reels you made for Instagram) and uploads them to **YouTube Shorts**. You choose the title, description, tags, the **day and time** and the **time zone**. It runs on your own computer, in your browser, and it uses your own YouTube channel and your own free Google keys. Nobody else can see or use them.

You keep posting to Instagram the way you do today. This tool handles the YouTube side so you don't have to upload each video by hand.

**What you need (all free):** a Windows, Mac or Linux computer, a YouTube channel, a Google account, and about 20 minutes for the first-time setup. After that, each upload takes a minute.

---

## The 7 steps

### 1. Install Python (one time)
1. Go to https://www.python.org/downloads/ and install the latest Python 3.
2. **Windows:** on the first screen of the installer, tick **"Add python.exe to PATH"**, then click Install.

(Optional: install [ffmpeg](https://ffmpeg.org/download.html). With it, the app warns you if a video is too long or not vertical. Everything works without it.)

### 2. Get the tool
Either:
- **Download:** on the project's GitHub page click **Code > Download ZIP**, unzip it, and open the folder named `shorts_uploader`. Or
- **Git:** `git clone https://github.com/sohampatki31-off/clipforge` and open the `shorts_uploader` folder.

You only need the `shorts_uploader` folder. Everything below happens inside it.

### 3. Have a YouTube channel
Sign in to https://www.youtube.com with the Google account you want to post from. If you don't have a channel yet, click your profile picture > **Create a channel**. In YouTube Studio (https://studio.youtube.com) open **Settings > Channel > Feature eligibility** and verify your phone number. Some YouTube features (such as longer videos and custom thumbnails) need it.

### 4. Create your Google keys (the "API key" part)
This tells Google that this tool is allowed to upload to *your* channel. Google changes the wording of its menus now and then; if a name below differs slightly, look for the closest one.

1. Open https://console.cloud.google.com and sign in with the same Google account.
2. Click the project picker at the top, then **New project**. Name it `shorts-uploader` and click **Create**. Make sure it is selected.
3. Open **APIs & Services > Library**, search for **YouTube Data API v3**, open it and click **Enable**.
4. Open **APIs & Services > OAuth consent screen** (it may be called **Google Auth Platform**). Click **Get started** or **Configure**, then:
   - App name: `Shorts Uploader`. Support email: your email.
   - Audience / user type: **External**.
   - Contact email: your email. Accept the terms and click **Create**.
5. On the same screen find **Audience** (or **Test users**) and click **Add users**. **Add your own Google email address.** If you skip this, Google shows "Access blocked" when you try to log in.
6. Open **APIs & Services > Credentials** (or **Clients**) > **Create credentials > OAuth client ID**.
   - Application type: **Desktop app**. Name: `Shorts Uploader`. Click **Create**.
7. Click **Download JSON**.
8. Rename the downloaded file to exactly **`client_secret.json`** and move it into the **`shorts_uploader/secrets`** folder.

> Use your **own** `client_secret.json`. Never use someone else's, and never send yours to anyone.

### 5. Start the app and connect YouTube
- **Windows:** double-click **`run.bat`**. The first start installs what it needs, then your browser opens at http://localhost:8900. Keep the black window open while you use the app.
- **Mac/Linux:** run `./run.sh` in this folder, then open http://localhost:8900.

At the top right click **Connect YouTube**. A Google page opens:
1. Pick your account.
2. You will see **"Google hasn't verified this app"**. That is normal, because it is your own private app. Click **Advanced > Go to Shorts Uploader (unsafe)**.
3. Allow the permissions and close the tab. The app now shows **Connected: your channel name**.

### 6. Upload videos
1. **Add videos:** drag them onto the page, press **choose files**, or copy them into the `videos` folder and press **Rescan**.
2. **Fill in each video:** title (up to 100 characters), description and tags. Use the original video file from your phone or editing app. Don't use screen recordings of Instagram.
3. **Choose when it goes out**, per video:
   - **Post now:** it uploads immediately, with the privacy set in Settings (public by default).
   - **Schedule:** pick a **date, time and time zone**. YouTube publishes it at that moment.
4. Press **Upload this one**, or **Upload all waiting videos** to send them one after another. A progress bar shows each upload.

### 7. Check the result, and read the two catches below
Each finished video shows its YouTube link. Open it and make sure it looks right.

---

## Choosing the day, time and time zone

- Set **your own time zone once** in **Settings > My time zone** (type a city name like `Asia/Kolkata`, `Europe/London` or `America/New_York`; the list suggests names as you type). Every schedule uses it unless you change it on a video.
- For each video you can pick a different time zone. That is handy if your audience lives somewhere else. For example, set `America/New_York` and `18:00` to reach people in New York at 6 pm their time.
- **Fill schedule** (section 2 on the page) is the fast way to plan a week. Say the start date and the times of day, for example `09:00, 18:00`, and it assigns the waiting videos in order: 2 per day at 9 am and 6 pm.
- The time must be **at least 10 minutes in the future**. The app refuses times in the past and times that don't exist on a clock-change day.
- **How scheduling works:** the video uploads **right away** as private, and YouTube itself makes it public at your chosen time. After the upload finishes you can switch the computer off. Videos you upload with **Post now** go live immediately.

---

## Things to know (please read)

**1. Videos may stay private until Google approves your project.**
Google forces videos uploaded through a *new, unverified* API project to **private**. If your videos show as private even though you chose public, the app tells you, and you have two options:
- Publish each one yourself in YouTube Studio (open the video > **Visibility** > Public, or choose **Schedule** there to pick the time).
- Or ask Google to approve your project with the free [API compliance audit form](https://support.google.com/youtube/contact/yt_api_form). It can take a few weeks. After approval, public and scheduled uploads work automatically.

**2. In Testing mode, the login expires after 7 days.**
If the app says the login failed after a week, press **Disconnect**, then **Connect YouTube** again. It takes 20 seconds.

**3. Upload limit.**
A new Google project gets 10,000 quota units a day, and one upload costs about 1,600. That is about **6 uploads per 24 hours**. The app counts this for you (top of the video list) and stops at the limit in Settings. You can ask Google for more later.

**4. What counts as a Short.**
Vertical or square, **up to 3 minutes**. The app adds `#Shorts` to the description for you (you can turn that off in Settings).

**5. Post your own videos.**
Uploading other people's videos can lead to copyright claims or strikes on your channel.

---

## Instagram

This folder only does **YouTube**. Keep posting to Instagram the way you do now. If you later want Instagram posting automated as well, the main project in the parent folder has an Instagram poster (see the main README). It needs a separate Meta developer setup, so start with YouTube first.

---

## Something not working?

| What you see | What to do |
|---|---|
| `secrets/client_secret.json missing` at the top | Step 4: the file must be named exactly `client_secret.json` and sit in `shorts_uploader/secrets`. |
| Google says **Access blocked** or **Error 403: access_denied** | Step 4, point 5: add your own email under **Test users / Audience**. |
| The window opens and closes at once, or Python isn't found | Step 1: install Python again with **Add python.exe to PATH** ticked. |
| **Connect YouTube** worked last week, now fails | Testing-mode login expired (above, point 2). Disconnect and connect again. |
| Video stays private | Above, point 1. |
| "Daily upload limit reached" | Wait until 24 hours after your earliest upload, or raise the limit in Settings if Google gave you more quota. |
| "The time must be at least 10 minutes from now" | Pick a later time, and check the time zone next to it. |
| The video isn't treated as a Short | It's longer than 3 minutes or wide (landscape). Re-export it vertical. |
| Port 8900 already in use | Close the other black window, then start again. |

## Your files and privacy

Everything stays on your computer: `secrets/` holds your Google login, `data/` holds the list and settings, and `videos/` holds your videos. None of it is uploaded to GitHub (a `.gitignore` takes care of that). To stop the app, close the black window.
