async function control(action) {
    try {
        const response = await fetch(`/api/control/${action}`, {
            method: "POST"
        });

        if (!response.ok) {
            throw new Error("Player command failed");
        }

        await updateStatus();
    } catch (error) {
        document.getElementById("connection").textContent =
            "Player connection unavailable";
    }
}

async function setVolume(value) {
    try {
        const response = await fetch("/api/volume", {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({ volume: Number(value) })
        });

        if (!response.ok) {
            throw new Error("Volume update failed");
        }

        document.getElementById("volume-value").textContent = value + "%";
    } catch (error) {
        document.getElementById("connection").textContent =
            "Could not change volume";
    }
}

async function updateStatus() {
    try {
        const response = await fetch("/api/status");

        if (!response.ok) {
            throw new Error("Status unavailable");
        }

        const data = await response.json();
        const status = data.status;
        const current = data.current;

        document.getElementById("connection").textContent =
            "Connected to PiRadio";

        document.getElementById("station").textContent =
            current.name || current.title || current.file || "PiRadio DAC";

        document.getElementById("track").textContent =
            current.artist
                ? current.artist + (current.title ? " — " + current.title : "")
                : (status.state || "Player ready");

        const volume = status.volume;
        if (volume !== undefined && volume !== null) {
            document.getElementById("volume").value = volume;
            document.getElementById("volume-value").textContent = volume + "%";
        }
    } catch (error) {
        document.getElementById("connection").textContent =
            "Waiting for player connection...";
    }
}

updateStatus();
setInterval(updateStatus, 5000);

let podcastSubscriptions = [];
let selectedPodcastSubscriptionId = "";
let recoveringDownloadMetadata = false;

function setPodcastMessage(message, type = "") {
    const messageElement = document.getElementById("podcast-message");
    messageElement.textContent = message;
    messageElement.className = "podcast-message" + (type ? " " + type : "");
}

async function readApiResponse(response, fallbackMessage) {
    let data = {};
    try {
        data = await response.json();
    } catch (error) {
        // Keep the request error useful even when the server returned no JSON.
    }

    if (!response.ok) {
        throw new Error(data.error || fallbackMessage);
    }
    return data;
}

function formatFileSize(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) return "File size unavailable";
    if (bytes < 1024) return Math.round(bytes) + " B";
    const kilobytes = bytes / 1024;
    if (kilobytes < 1024) return kilobytes.toFixed(kilobytes < 10 ? 1 : 0) + " KB";
    const megabytes = kilobytes / 1024;
    if (megabytes < 1024) return megabytes.toFixed(1) + " MB";
    return (megabytes / 1024).toFixed(1) + " GB";
}

function renderStorageSummary(storage) {
    const summary = document.getElementById("storage-summary");
    summary.replaceChildren();
    summary.className = "storage-summary";
    if (!storage || !storage.available) {
        summary.textContent = "Pi filesystem storage information is unavailable.";
        return;
    }

    summary.textContent = "Podcast downloads: " + formatFileSize(storage.podcast_bytes)
        + " · Pi filesystem: " + formatFileSize(storage.filesystem_total_bytes) + " total"
        + " · " + formatFileSize(storage.filesystem_free_bytes) + " free";
    if (storage.low_space) {
        summary.classList.add("warning");
        summary.textContent += " · Low disk space";
    }
}

function setDownloadsMessage(message, type = "") {
    const element = document.getElementById("downloads-message");
    element.textContent = message;
    element.className = "podcast-message" + (type ? " " + type : "");
}

async function loadDownloadedEpisodes(successMessage = "") {
    const list = document.getElementById("downloaded-episodes");
    const refresh = document.getElementById("refresh-downloads");
    refresh.disabled = true;
    document.getElementById("recover-download-metadata").disabled = true;
    setDownloadsMessage("Loading downloaded episodes...");
    try {
        const response = await fetch("/api/podcasts/downloads");
        const data = await readApiResponse(response, "Could not load downloaded episodes.");
        renderStorageSummary(data.storage);
        const downloads = Array.isArray(data.downloads) ? data.downloads : [];
        list.replaceChildren();
        if (!downloads.length) {
            const empty = document.createElement("p");
            empty.className = "empty-state";
            empty.textContent = "No downloaded episodes yet.";
            list.append(empty);
            setDownloadsMessage(successMessage || "Your downloaded episodes are up to date.", "success");
            return true;
        }

        downloads.forEach((episode) => {
            const card = document.createElement("article");
            card.className = "episode-card";
            const details = document.createElement("div");
            details.className = "episode-details";
            const title = document.createElement("h3");
            title.className = "episode-title";
            title.textContent = episode.title || "Unknown episode";
            const podcast = document.createElement("p");
            podcast.className = "episode-date";
            podcast.textContent = (episode.podcast_name || "Unknown podcast") + " · " + formatFileSize(episode.file_size);
            details.append(title, podcast);

            const actions = document.createElement("div");
            actions.className = "download-actions";
            const play = document.createElement("button");
            play.type = "button";
            play.className = "episode-play";
            play.textContent = "Play";
            play.disabled = recoveringDownloadMetadata;
            play.dataset.downloadId = episode.download_id;
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "download-delete";
            remove.textContent = "Delete";
            remove.disabled = recoveringDownloadMetadata;
            remove.dataset.downloadId = episode.download_id;
            remove.dataset.episodeTitle = episode.title || "this episode";
            actions.append(play, remove);
            card.append(details, actions);
            list.append(card);
        });
        setDownloadsMessage(successMessage || downloads.length + " downloaded episode" + (downloads.length === 1 ? "" : "s") + " available.", "success");
        return true;
    } catch (error) {
        renderStorageSummary(null);
        list.replaceChildren();
        const failed = document.createElement("p");
        failed.className = "empty-state";
        failed.textContent = "Downloaded episodes could not be loaded.";
        list.append(failed);
        setDownloadsMessage(error.message || "Could not load downloaded episodes.", "error");
        return false;
    } finally {
        refresh.disabled = recoveringDownloadMetadata;
        document.getElementById("recover-download-metadata").disabled = recoveringDownloadMetadata;
    }
}

async function recoverDownloadedEpisodeMetadata() {
    const button = document.getElementById("recover-download-metadata");
    if (recoveringDownloadMetadata) return;
    recoveringDownloadMetadata = true;
    button.disabled = true;
    document.getElementById("refresh-downloads").disabled = true;
    document.querySelectorAll("#downloaded-episodes .episode-play, #downloaded-episodes .download-delete")
        .forEach((control) => { control.disabled = true; });
    button.textContent = "Recovering...";
    setDownloadsMessage("Checking downloaded episodes against current podcast feeds...");
    try {
        const response = await fetch("/api/podcasts/downloads/recover", { method: "POST" });
        const result = await readApiResponse(response, "Could not recover episode information.");
        const summary = "Recovered " + result.recovered + " of " + result.scanned
            + " scanned episodes; " + result.unmatched + " remain unmatched, "
            + result.skipped + " skipped, and " + result.feed_errors + " feed error"
            + (result.feed_errors === 1 ? "." : "s.");
        const refreshed = await loadDownloadedEpisodes(summary);
        if (refreshed && result.feed_errors) setDownloadsMessage(summary, "warning");
    } catch (error) {
        setDownloadsMessage(error.message || "Could not recover episode information.", "error");
    } finally {
        recoveringDownloadMetadata = false;
        button.disabled = false;
        button.textContent = "Recover Episode Information";
        document.getElementById("refresh-downloads").disabled = false;
        document.querySelectorAll("#downloaded-episodes .episode-play, #downloaded-episodes .download-delete")
            .forEach((control) => { control.disabled = false; });
    }
}

async function playDownloadedEpisode(button) {
    const id = button.dataset.downloadId;
    if (!id) return;
    button.disabled = true;
    button.textContent = "Starting...";
    setDownloadsMessage("Starting downloaded episode...");
    try {
        const response = await fetch("/api/podcasts/downloads/" + encodeURIComponent(id) + "/play", { method: "POST" });
        await readApiResponse(response, "Could not play this downloaded episode.");
        setDownloadsMessage("Downloaded episode started in the player.", "success");
    } catch (error) {
        setDownloadsMessage(error.message || "Could not play this downloaded episode.", "error");
    } finally {
        button.disabled = false;
        button.textContent = "Play";
    }
}

async function deleteDownloadedEpisode(button) {
    const id = button.dataset.downloadId;
    const title = button.dataset.episodeTitle || "this episode";
    if (!id || !window.confirm("Delete “" + title + "” from downloaded episodes? This will not remove its podcast subscription.")) return;
    button.disabled = true;
    setDownloadsMessage("Deleting downloaded episode...");
    try {
        const response = await fetch("/api/podcasts/downloads/" + encodeURIComponent(id), { method: "DELETE" });
        const result = await readApiResponse(response, "Could not delete this downloaded episode.");
        await loadDownloadedEpisodes();
        if (result.deleted && (result.mpd_needs_attention || result.metadata_deleted === false)) {
            setDownloadsMessage(result.warning || "The episode was deleted, but MPD needs attention.", "warning");
        } else if (result.deleted) {
            setDownloadsMessage("Downloaded episode deleted.", "success");
        } else {
            setDownloadsMessage("The episode was not deleted.", "error");
        }
    } catch (error) {
        button.disabled = false;
        setDownloadsMessage(error.message || "Could not delete this downloaded episode.", "error");
    }
}

async function loadPodcastSubscriptions(selectedId = "") {
    const refreshButton = document.getElementById("refresh-episodes");
    refreshButton.disabled = true;

    try {
        const response = await fetch("/api/podcasts/subscriptions");
        const data = await readApiResponse(response, "Could not load podcast subscriptions.");
        podcastSubscriptions = Array.isArray(data.subscriptions) ? data.subscriptions : [];
        const selectedSubscription = podcastSubscriptions.find((item) => item.id === selectedId)
            || podcastSubscriptions.find((item) => item.id === selectedPodcastSubscriptionId)
            || podcastSubscriptions[0];
        selectedPodcastSubscriptionId = selectedSubscription ? selectedSubscription.id : "";
        renderPodcastSubscriptions();

        refreshButton.disabled = !selectedPodcastSubscriptionId;
        if (selectedPodcastSubscriptionId) {
            await loadPodcastEpisodes(selectedPodcastSubscriptionId);
        } else {
            showEpisodeMessage("Add a podcast to see its episodes here.");
        }
    } catch (error) {
        podcastSubscriptions = [];
        selectedPodcastSubscriptionId = "";
        renderPodcastSubscriptions("Could not load podcasts.");
        showEpisodeMessage("Podcast subscriptions could not be loaded.");
        setPodcastMessage(error.message || "Could not load podcast subscriptions.", "error");
    }
}

function renderPodcastSubscriptions(emptyMessage = "No podcasts added yet.") {
    const list = document.getElementById("podcast-subscriptions");
    list.replaceChildren();

    if (!podcastSubscriptions.length) {
        const empty = document.createElement("p");
        empty.className = "empty-state";
        empty.textContent = emptyMessage;
        list.append(empty);
        return;
    }

    podcastSubscriptions.forEach((subscription) => {
        const row = document.createElement("div");
        row.className = "subscription-row";

        const choice = document.createElement("button");
        choice.type = "button";
        choice.className = "subscription-choice";
        choice.textContent = subscription.title || subscription.feed_url || "Untitled podcast";
        choice.dataset.subscriptionId = subscription.id;
        choice.setAttribute("aria-pressed", String(subscription.id === selectedPodcastSubscriptionId));
        if (subscription.id === selectedPodcastSubscriptionId) {
            choice.classList.add("is-selected");
        }

        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "subscription-remove";
        remove.textContent = "Remove";
        remove.dataset.subscriptionId = subscription.id;
        remove.dataset.subscriptionTitle = subscription.title || subscription.feed_url || "this podcast";
        remove.setAttribute("aria-label", "Remove " + (subscription.title || "podcast"));

        row.append(choice, remove);
        list.append(row);
    });
}

function showEpisodeMessage(message) {
    const list = document.getElementById("podcast-episodes");
    list.replaceChildren();
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = message;
    list.append(empty);
}

function formatEpisodeDate(value) {
    if (!value) {
        return "Publication date unavailable";
    }
    const parsedDate = new Date(value);
    if (Number.isNaN(parsedDate.getTime())) {
        return value;
    }
    return parsedDate.toLocaleDateString(undefined, {
        year: "numeric",
        month: "short",
        day: "numeric"
    });
}

async function loadPodcastEpisodes(subscriptionId) {
    const refreshButton = document.getElementById("refresh-episodes");
    const list = document.getElementById("podcast-episodes");
    if (!subscriptionId) {
        refreshButton.disabled = true;
        showEpisodeMessage("Choose a podcast to load its episodes.");
        return;
    }

    refreshButton.disabled = true;
    showEpisodeMessage("Loading episodes...");
    try {
        const response = await fetch(
            "/api/podcasts/subscriptions/" + encodeURIComponent(subscriptionId) + "/episodes"
        );
        const data = await readApiResponse(response, "Could not load episodes.");
        const episodes = Array.isArray(data.episodes) ? data.episodes : [];
        list.replaceChildren();

        if (!episodes.length) {
            showEpisodeMessage("No episodes were found in this feed.");
            return;
        }

        episodes.forEach((episode) => {
            const card = document.createElement("article");
            card.className = "episode-card";

            const details = document.createElement("div");
            details.className = "episode-details";

            const title = document.createElement("h3");
            title.className = "episode-title";
            title.textContent = episode.title || "Untitled episode";

            const published = document.createElement("p");
            published.className = "episode-date";
            published.textContent = formatEpisodeDate(episode.published);

            const playButton = document.createElement("button");
            playButton.type = "button";
            playButton.className = "episode-play";
            playButton.textContent = "Play";
            playButton.disabled = !episode.id || !episode.audio_url;
            playButton.dataset.episodeId = episode.id || "";
            playButton.dataset.subscriptionId = subscriptionId;

            details.append(title, published);
            card.append(details, playButton);
            list.append(card);
        });
    } catch (error) {
        showEpisodeMessage("Episodes could not be loaded.");
        setPodcastMessage(error.message || "Could not load episodes.", "error");
    } finally {
        refreshButton.disabled = !selectedPodcastSubscriptionId;
    }
}

async function addPodcast(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const input = document.getElementById("podcast-feed-url");
    const submitButton = form.querySelector("button[type='submit']");
    const feedUrl = input.value.trim();
    submitButton.disabled = true;
    setPodcastMessage("Checking and adding podcast feed...");

    try {
        const response = await fetch("/api/podcasts/subscriptions", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ feed_url: feedUrl })
        });
        const data = await readApiResponse(response, "Could not add this podcast.");
        const subscription = data.subscription || data;
        if (!subscription.id) {
            throw new Error("The server did not return a podcast subscription.");
        }

        input.value = "";
        setPodcastMessage(
            data.already_subscribed ? "This podcast is already in your library." : "Podcast added successfully.",
            "success"
        );
        await loadPodcastSubscriptions(subscription.id);
    } catch (error) {
        setPodcastMessage(error.message || "Could not add this podcast.", "error");
    } finally {
        submitButton.disabled = false;
    }
}

async function playPodcastEpisode(button) {
    const subscriptionId = button.dataset.subscriptionId;
    const episodeId = button.dataset.episodeId;
    if (!subscriptionId || !episodeId) {
        return;
    }

    const buttons = document.querySelectorAll(".episode-play");
    const originalDisabledStates = Array.from(buttons, (item) => item.disabled);
    buttons.forEach((item) => { item.disabled = true; });
    button.textContent = "Starting...";
    setPodcastMessage("Downloading episode and starting playback...");

    try {
        const response = await fetch(
            "/api/podcasts/subscriptions/" + encodeURIComponent(subscriptionId) + "/play",
            {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ episode_id: episodeId })
            }
        );
        await readApiResponse(response, "Could not start this episode.");
        setPodcastMessage("Episode started in the player.", "success");
        await loadDownloadedEpisodes();
    } catch (error) {
        setPodcastMessage(error.message || "Could not start this episode.", "error");
    } finally {
        buttons.forEach((item, index) => { item.disabled = originalDisabledStates[index]; });
        button.textContent = "Play";
    }
}

async function removePodcastSubscription(button) {
    const subscriptionId = button.dataset.subscriptionId;
    const title = button.dataset.subscriptionTitle || "this podcast";
    if (!subscriptionId || !window.confirm(
        "Remove “" + title + "” from your subscriptions? Downloaded episodes will be kept."
    )) {
        return;
    }

    button.disabled = true;
    setPodcastMessage("Removing podcast subscription...");
    try {
        const response = await fetch(
            "/api/podcasts/subscriptions/" + encodeURIComponent(subscriptionId),
            { method: "DELETE" }
        );
        await readApiResponse(response, "Could not remove this podcast.");

        podcastSubscriptions = podcastSubscriptions.filter((item) => item.id !== subscriptionId);
        const removedSelectedSubscription = selectedPodcastSubscriptionId === subscriptionId;
        if (removedSelectedSubscription) {
            selectedPodcastSubscriptionId = podcastSubscriptions.length ? podcastSubscriptions[0].id : "";
        }
        renderPodcastSubscriptions();
        setPodcastMessage("Podcast subscription removed. Downloaded episodes were kept.", "success");

        if (removedSelectedSubscription) {
            if (selectedPodcastSubscriptionId) {
                await loadPodcastEpisodes(selectedPodcastSubscriptionId);
            } else {
                showEpisodeMessage("Add a podcast to see its episodes here.");
            }
        }
    } catch (error) {
        button.disabled = false;
        setPodcastMessage(error.message || "Could not remove this podcast.", "error");
    }
}

document.getElementById("podcast-form").addEventListener("submit", addPodcast);
document.getElementById("podcast-subscriptions").addEventListener("click", (event) => {
    const removeButton = event.target.closest(".subscription-remove");
    if (removeButton) {
        removePodcastSubscription(removeButton);
        return;
    }

    const choiceButton = event.target.closest(".subscription-choice");
    if (choiceButton && choiceButton.dataset.subscriptionId !== selectedPodcastSubscriptionId) {
        selectedPodcastSubscriptionId = choiceButton.dataset.subscriptionId;
        renderPodcastSubscriptions();
        setPodcastMessage("");
        loadPodcastEpisodes(selectedPodcastSubscriptionId);
    }
});
document.getElementById("refresh-episodes").addEventListener("click", () => {
    loadPodcastEpisodes(selectedPodcastSubscriptionId);
});
document.getElementById("podcast-episodes").addEventListener("click", (event) => {
    const button = event.target.closest(".episode-play");
    if (button && !button.disabled) {
        playPodcastEpisode(button);
    }
});
document.getElementById("refresh-downloads").addEventListener("click", () => loadDownloadedEpisodes());
document.getElementById("recover-download-metadata").addEventListener("click", recoverDownloadedEpisodeMetadata);
document.getElementById("downloaded-episodes").addEventListener("click", (event) => {
    const playButton = event.target.closest(".episode-play");
    const deleteButton = event.target.closest(".download-delete");
    if (playButton && !playButton.disabled) playDownloadedEpisode(playButton);
    if (deleteButton && !deleteButton.disabled) deleteDownloadedEpisode(deleteButton);
});

loadPodcastSubscriptions();
loadDownloadedEpisodes();
