# Cognimates Offline

**Can a child teach a dog that putting a ball away means playtime is over?**

[Watch or download the 66-second demo (MP4)](https://github.com/hackidemia/cognimates-website/raw/refs/heads/cognimates-offline-demo/offline/Cognimates-Offline.mp4) · [Captions (WebVTT)](./Cognimates-Offline.vtt)

[![A virtual dog chases a ball, then rests after one new example. Open the full video.](./preview.gif)](https://github.com/hackidemia/cognimates-website/raw/refs/heads/cognimates-offline-demo/offline/Cognimates-Offline.mp4)

*This short preview is sped up. The full recording shows a scripted browser session with real local predictions. External connections were blocked during the activity. All phrases are invented.*

In this standalone adaptation of the Cognimates [Good Boy project](../_data/projects.yml) and [Text extension](../_data/extensions.yml), learners decide what a phrase means, inspect the closest example, and change what the dog does. The original activity used an IBM Watson text service. This version runs a small model on the computer after setup. It covers one activity from the larger Cognimates editor.

## Try the correction

1. Run **The ball goes back in the box.** The starter examples lead the dog to play. Look at the closest example.
2. Run **The ball is back in its box.** Choose **Teach as Rest** to tell the dog how your group uses that phrase.
3. Run the first sentence again. Does the dog still chase the ball? Compare the nearest examples before and after.
4. Change the action for a label or remove an example. Predict what will happen, then test your prediction. **Reset** restores the starter activity.

## Set up and run

Use a Mac or Linux computer with Git, Bash and [uv](https://docs.astral.sh/uv/getting-started/installation/) 0.8.12 or newer. Run these commands while online to download the demo without the full website history.

```bash
git clone --depth 1 --filter=blob:none --sparse --branch cognimates-offline-demo https://github.com/hackidemia/cognimates-website.git cognimates-demo
cd cognimates-demo
git sparse-checkout set offline
cd offline
bash setup.sh
```

Setup creates a Python 3.12 environment, installs [the required packages](./requirements.txt), fetches the pinned [MiniLM model](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/c9745ed1d9f207416be6d2e6f8de32d1f16199bf) and runs a local prediction check. The installer requests CPU wheels on x86-64 Linux. The model weights and Python packages are separate downloads.

Disconnect from the internet and start the local server from the same folder.

```bash
bash run.sh
```

Open [127.0.0.1:8787](http://127.0.0.1:8787/) in a browser on that computer. Press Ctrl+C in the terminal to stop. The server binds only to the loopback address. It requires the local model files and exits if they are missing.

To verify an existing installation or install from a populated local cache, run the following without internet access.

```bash
bash setup.sh --offline
.venv/bin/python -m unittest -v test_server
```

## What the model learns

The [server](./server.py) encodes the phrase and all current examples together on the CPU using `all-MiniLM-L6-v2`. It compares normalized sentence vectors and returns the label of the nearest example. A correction changes the examples used in the next prediction. The model weights stay fixed. The displayed scores show cosine similarity, which can be misleading for ambiguous phrases. Try another wording to see where the model struggles. The starter activity is in English.

## What stays private

The page sends examples and test phrases only to the local server, which does not log or save them. The page keeps edits in memory. Use invented examples and avoid entering personal details. Reloading clears the working example set.

**Community Pack** shows the exact JSON file before download. It includes six fixed starter examples, the actions you select, model information and a consent card. Learner-entered text, query history and embeddings stay out of both private and approved files. Each time you open the card, sharing starts turned off. The app never uploads the file.

This prototype exports an unsigned file. It has no importer, signature verification or remote deletion. The card communicates the maker’s wishes. It cannot enforce them or recall copies.
