let downloadedEpisodesByPath = Object.create(null);
let latestStatusData = null;
let currentArtworkKey = "";
let stationFavorites = [];
let lastStationSearchResults = [];

function renderNowPlaying(data) {
    if (!data || !data.current || !data.status) return;
    const current = data.current;
    const podcast = downloadedEpisodesByPath[current.file];
    const subscription = podcast && podcast.subscription_id
        ? podcastSubscriptions.find((item) => item.id === podcast.subscription_id)
        : null;
    const podcastDetails = podcast ? {
        ...podcast,
        podcast_name: podcast.podcast_name || (subscription && subscription.title),
        artwork_url: subscription ? subscription.artwork_url : ""
    } : null;
    const stationDetails = !podcastDetails ? data.station : null;

    document.getElementById("station").textContent = podcastDetails
        ? (podcastDetails.podcast_name || current.name || "Podcast")
        : (stationDetails && stationDetails.name
            ? stationDetails.name
            : (current.name || current.title || current.file || "PiRadio DAC"));
    document.getElementById("track").textContent = podcastDetails
        ? (podcastDetails.title || current.title || "Unknown episode")
        : (current.artist && current.title
            ? current.artist + " — " + current.title
            : (current.title || current.artist || data.status.state || "Player ready"));

    renderStationSelection(stationDetails && stationDetails.id ? stationDetails.id : "");

    const stationArtwork = podcastDetails
        ? ""
        : STATION_ARTWORK_BY_STREAM[current.file] || "";
    renderArtwork(podcastDetails, stationArtwork, current.file);
}

function renderStationSelection(stationId) {
    document.querySelectorAll(".station-card[data-station-id]").forEach((button) => {
        button.setAttribute("aria-pressed", String(button.dataset.stationId === stationId));
    });
}

async function selectStation(button) {
    const stationId = button.dataset.stationId;
    if (!stationId) return;
    const buttons = document.querySelectorAll(".station-card[data-station-id]");
    buttons.forEach((item) => { item.disabled = true; });
    document.getElementById("connection").textContent = "Starting "
        + button.textContent.trim() + "...";
    try {
        const response = await fetch(
            "/api/stations/" + encodeURIComponent(stationId) + "/play",
            { method: "POST" }
        );
        const result = await readApiResponse(response, "Could not start this station.");
        if (result.station) renderStationSelection(result.station.id);
        await updateStatus();
    } catch (error) {
        document.getElementById("connection").textContent =
            error.message || "Could not start this station.";
    } finally {
        buttons.forEach((item) => { item.disabled = false; });
    }
}

function stationMeta(station) {
    return [station.country, station.tags, station.codec].filter(Boolean).join(" · ");
}

function renderStationResults(container, stations, isFavoriteList = false) {
    container.replaceChildren();
    if (!stations.length) {
        const empty = document.createElement("p");
        empty.className = "station-message";
        empty.textContent = isFavoriteList ? "Save stations from search to keep them here." : "No stations found. Try another name or genre.";
        container.append(empty);
        return;
    }

    stations.forEach((station) => {
        const row = document.createElement("div");
        row.className = "station-result";
        const copy = document.createElement("div");
        copy.className = "station-result-copy";
        const name = document.createElement("span");
        name.className = "station-result-name";
        name.textContent = station.name;
        copy.append(name);
        const metaText = stationMeta(station);
        if (metaText) {
            const meta = document.createElement("span");
            meta.className = "station-result-meta";
            meta.textContent = metaText;
            copy.append(meta);
        }
        const actions = document.createElement("div");
        actions.className = "station-result-actions";
        const play = document.createElement("button");
        play.type = "button";
        play.className = "station-play";
        play.dataset.stationAction = "play";
        play.textContent = "Play";
        play.setAttribute("aria-label", "Play " + station.name);
        const favorite = document.createElement("button");
        favorite.type = "button";
        favorite.dataset.stationAction = isFavoriteList ? "remove" : "favorite";
        favorite.textContent = isFavoriteList ? "×" : (stationFavorites.some((item) => item.id === station.id) ? "★" : "☆");
        favorite.setAttribute("aria-label", isFavoriteList ? "Remove " + station.name + " from saved stations" : "Save " + station.name);
        favorite.title = favorite.getAttribute("aria-label");
        actions.append(play, favorite);
        row.append(copy, actions);
        row.dataset.station = JSON.stringify(station);
        container.append(row);
    });
}

async function loadStationFavorites() {
    const container = document.getElementById("station-favorites");
    try {
        const response = await fetch("/api/stations/favorites");
        const data = await readApiResponse(response, "Could not load saved stations.");
        stationFavorites = Array.isArray(data.favorites) ? data.favorites : [];
        renderStationResults(container, stationFavorites, true);
    } catch (error) {
        container.textContent = error.message || "Could not load saved stations.";
        container.classList.add("station-message");
    }
}

async function searchStations(event) {
    event.preventDefault();
    const input = document.getElementById("station-search");
    const message = document.getElementById("station-search-message");
    const results = document.getElementById("station-search-results");
    const query = input.value.trim();
    if (query.length < 2) {
        message.textContent = "Enter at least two characters.";
        results.replaceChildren();
        return;
    }
    message.textContent = "Searching stations...";
    results.replaceChildren();
    try {
        const response = await fetch("/api/stations/search?q=" + encodeURIComponent(query));
        const data = await readApiResponse(response, "Could not search stations.");
        const stations = Array.isArray(data.stations) ? data.stations : [];
        lastStationSearchResults = stations;
        message.textContent = stations.length ? stations.length + " stations found" : "No stations found.";
        renderStationResults(results, stations);
    } catch (error) {
        message.textContent = error.message || "Could not search stations.";
    }
}

async function stationAction(event) {
    const button = event.target.closest("button[data-station-action]");
    const row = button && button.closest(".station-result");
    if (!button || !row || button.disabled) return;
    const station = JSON.parse(row.dataset.station);
    const action = button.dataset.stationAction;
    button.disabled = true;
    try {
        let response;
        if (action === "play") {
            response = await fetch("/api/stations/play", {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(station)
            });
            const result = await readApiResponse(response, "Could not start this station.");
            if (result.station) renderStationSelection(result.station.id);
            document.getElementById("connection").textContent = "Playing " + station.name;
            await updateStatus();
            setMainView("player");
        } else if (action === "remove") {
            response = await fetch("/api/stations/favorites/" + encodeURIComponent(station.id), { method: "DELETE" });
            const data = await readApiResponse(response, "Could not remove this station.");
            stationFavorites = data.favorites || [];
            renderStationResults(document.getElementById("station-favorites"), stationFavorites, true);
            renderStationResults(document.getElementById("station-search-results"), lastStationSearchResults);
        } else {
            response = await fetch("/api/stations/favorites", {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(station)
            });
            const data = await readApiResponse(response, "Could not save this station.");
            stationFavorites = data.favorites || [];
            renderStationResults(document.getElementById("station-favorites"), stationFavorites, true);
            renderStationResults(document.getElementById("station-search-results"), lastStationSearchResults);
        }
    } catch (error) {
        document.getElementById("station-search-message").textContent = error.message || "Station action failed.";
    } finally {
        button.disabled = false;
    }
}

function renderArtwork(podcast, stationArtwork = "", streamUri = "") {
    const container = document.getElementById("artwork");
    const image = document.getElementById("artwork-image");
    if (!container || !image) return;

    let artworkKey = "no-artwork";
    let artworkSource = "";
    if (podcast && podcast.subscription_id) {
        const artworkUrl = podcast.artwork_url || "";
        artworkKey = "podcast:" + podcast.subscription_id + "|" + artworkUrl;
        if (artworkUrl) {
            artworkSource = "/api/podcasts/subscriptions/"
                + encodeURIComponent(podcast.subscription_id)
                + "/artwork?v=" + artworkVersion(artworkUrl);
        }
    } else if (!podcast && stationArtwork) {
        artworkKey = "station:" + streamUri + "|" + stationArtwork;
        artworkSource = stationArtwork;
    }

    if (artworkKey === currentArtworkKey) return;
    currentArtworkKey = artworkKey;
    image.hidden = true;
    container.classList.remove("is-showing-image");
    if (!artworkSource) {
        return;
    }

    if (image.dataset.artworkKey === artworkKey) {
        if (image.dataset.artworkFailed === "true") return;
        if (image.complete && image.naturalWidth > 0) {
            image.hidden = false;
            container.classList.add("is-showing-image");
        }
        return;
    }

    image.dataset.artworkKey = artworkKey;
    image.dataset.artworkFailed = "false";
    image.onload = () => {
        if (currentArtworkKey !== artworkKey) return;
        image.hidden = false;
        container.classList.add("is-showing-image");
    };
    image.onerror = () => {
        if (currentArtworkKey !== artworkKey) return;
        image.dataset.artworkFailed = "true";
        image.hidden = true;
        container.classList.remove("is-showing-image");
    };
    image.src = artworkSource;
}

function artworkVersion(url) {
    let hash = 2166136261;
    for (let index = 0; index < url.length; index += 1) {
        hash ^= url.charCodeAt(index);
        hash = Math.imul(hash, 16777619);
    }
    return (hash >>> 0).toString(36);
}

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
        latestStatusData = { status, current, station: data.station || null };

        document.getElementById("connection").textContent =
            "Connected to PiRadio";

        renderNowPlaying(latestStatusData);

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
let podcastEpisodesBySubscription = {};
let podcastRefreshErrors = {};
let podcastRefreshInProgress = false;
let podcastEpisodeRefreshInProgress = false;
let podcastEpisodeLoadingSubscriptionId = "";
let podcastEpisodeLoadRequestedId = "";
let recoveringDownloadMetadata = false;

function updateDownloadedEpisodeIndex(downloads) {
    downloadedEpisodesByPath = Object.create(null);
    downloads.forEach((episode) => {
        if (episode.relative_path) {
            downloadedEpisodesByPath[episode.relative_path] = episode;
        }
    });
    renderNowPlaying(latestStatusData);
}

async function syncPodcastArtworkMetadata() {
    try {
        const response = await fetch("/api/podcasts/subscriptions");
        const data = await readApiResponse(response, "Could not refresh podcast artwork metadata.");
        const currentById = new Map((data.subscriptions || []).map((item) => [item.id, item]));
        podcastSubscriptions.forEach((subscription) => {
            const updated = currentById.get(subscription.id);
            if (updated) {
                subscription.artwork_url = updated.artwork_url || "";
                subscription.title = updated.title || subscription.title;
            }
        });
        renderNowPlaying(latestStatusData);
    } catch (error) {
        // A metadata refresh must not interrupt the existing podcast refresh flow.
    }
}

function setPodcastMessage(message, type = "") {
    const messageElement = document.getElementById("podcast-message");
    messageElement.textContent = message;
    messageElement.className = "podcast-message" + (type ? " " + type : "");
}

function updatePodcastRefreshButtons() {
    const refreshing = podcastRefreshInProgress || podcastEpisodeRefreshInProgress;
    document.getElementById("refresh-podcasts").disabled = refreshing || !podcastSubscriptions.length;
    document.getElementById("refresh-episodes").disabled = refreshing || !selectedPodcastSubscriptionId;
}

function formatPodcastRefreshStatus(subscription) {
    const error = podcastRefreshErrors[subscription.id];
    const lastRefresh = subscription.last_successful_refresh;
    const date = lastRefresh ? new Date(lastRefresh) : null;
    const timestamp = date && !Number.isNaN(date.getTime())
        ? "Last refreshed " + date.toLocaleString()
        : "Not refreshed yet";
    return { timestamp, error };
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
        updateDownloadedEpisodeIndex(downloads);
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
        updateDownloadedEpisodeIndex([]);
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
        renderNowPlaying(latestStatusData);
        podcastRefreshErrors = {};
        const selectedSubscription = podcastSubscriptions.find((item) => item.id === selectedId)
            || podcastSubscriptions.find((item) => item.id === selectedPodcastSubscriptionId)
            || podcastSubscriptions[0];
        selectedPodcastSubscriptionId = selectedSubscription ? selectedSubscription.id : "";
        renderPodcastSubscriptions();

        updatePodcastRefreshButtons();
        if (selectedPodcastSubscriptionId) {
            await loadPodcastEpisodes(selectedPodcastSubscriptionId);
        } else {
            showEpisodeMessage("Add a podcast to see its episodes here.");
        }
    } catch (error) {
        podcastSubscriptions = [];
        selectedPodcastSubscriptionId = "";
        renderNowPlaying(latestStatusData);
        renderPodcastSubscriptions("Could not load podcasts.");
        showEpisodeMessage("Podcast subscriptions could not be loaded.");
        setPodcastMessage(error.message || "Could not load podcast subscriptions.", "error");
        updatePodcastRefreshButtons();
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
        const details = document.createElement("div");
        details.className = "subscription-details";

        const choice = document.createElement("button");
        choice.type = "button";
        choice.className = "subscription-choice";
        choice.textContent = subscription.title || subscription.feed_url || "Untitled podcast";
        choice.dataset.subscriptionId = subscription.id;
        choice.setAttribute("aria-pressed", String(subscription.id === selectedPodcastSubscriptionId));
        if (subscription.id === selectedPodcastSubscriptionId) {
            choice.classList.add("is-selected");
        }
        details.append(choice);

        const status = formatPodcastRefreshStatus(subscription);
        const statusElement = document.createElement("p");
        statusElement.className = "subscription-status" + (status.error ? " error" : "");
        statusElement.textContent = status.error
            ? status.timestamp + " · Refresh failed: " + status.error
            : status.timestamp;
        details.append(statusElement);

        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "subscription-remove";
        remove.textContent = "Remove";
        remove.dataset.subscriptionId = subscription.id;
        remove.dataset.subscriptionTitle = subscription.title || subscription.feed_url || "this podcast";
        remove.setAttribute("aria-label", "Remove " + (subscription.title || "podcast"));

        row.append(details, remove);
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
    if (!subscriptionId || podcastRefreshInProgress) return;
    if (podcastEpisodeRefreshInProgress) {
        podcastEpisodeLoadRequestedId = subscriptionId === podcastEpisodeLoadingSubscriptionId
            ? ""
            : subscriptionId;
        if (subscriptionId === selectedPodcastSubscriptionId) {
            showEpisodeMessage("Loading episodes...");
        }
        return;
    }
    podcastEpisodeRefreshInProgress = true;
    podcastEpisodeLoadingSubscriptionId = subscriptionId;
    updatePodcastRefreshButtons();
    if (subscriptionId === selectedPodcastSubscriptionId) {
        showEpisodeMessage("Loading episodes...");
    }
    try {
        const response = await fetch(
            "/api/podcasts/subscriptions/" + encodeURIComponent(subscriptionId) + "/episodes"
        );
        const data = await readApiResponse(response, "Could not load episodes.");
        const episodes = Array.isArray(data.episodes) ? data.episodes : [];
        podcastEpisodesBySubscription[subscriptionId] = episodes;
        delete podcastRefreshErrors[subscriptionId];
        const subscription = podcastSubscriptions.find((item) => item.id === subscriptionId);
        if (subscription) renderPodcastSubscriptions();
        if (subscriptionId === selectedPodcastSubscriptionId) {
            renderPodcastEpisodes(subscriptionId, episodes);
        }
    } catch (error) {
        if (subscriptionId === selectedPodcastSubscriptionId) {
            showEpisodeMessage("Episodes could not be loaded.");
            setPodcastMessage(error.message || "Could not load episodes.", "error");
        }
    } finally {
        const requestedSubscriptionId = podcastEpisodeLoadRequestedId;
        podcastEpisodeLoadRequestedId = "";
        podcastEpisodeLoadingSubscriptionId = "";
        podcastEpisodeRefreshInProgress = false;
        updatePodcastRefreshButtons();
        if (requestedSubscriptionId
                && requestedSubscriptionId === selectedPodcastSubscriptionId
                && requestedSubscriptionId !== subscriptionId
                && !podcastRefreshInProgress) {
            loadPodcastEpisodes(requestedSubscriptionId);
        }
    }
}

function renderPodcastEpisodes(subscriptionId, episodes) {
    const list = document.getElementById("podcast-episodes");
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
}

async function refreshPodcastSubscriptions() {
    if (podcastRefreshInProgress || podcastEpisodeRefreshInProgress) return;
    const button = document.getElementById("refresh-podcasts");
    podcastRefreshInProgress = true;
    button.textContent = "Refreshing Podcasts...";
    updatePodcastRefreshButtons();
    setPodcastMessage("Checking every subscribed podcast feed...");
    try {
        const response = await fetch("/api/podcasts/subscriptions/refresh", { method: "POST" });
        const data = await readApiResponse(response, "Could not refresh podcast feeds.");
        const results = Array.isArray(data.results) ? data.results : [];
        const errors = [];
        results.forEach((result) => {
            const subscription = podcastSubscriptions.find((item) => item.id === result.subscription_id);
            if (!subscription) return;
            subscription.last_successful_refresh = result.last_successful_refresh || null;
            if (result.error) {
                podcastRefreshErrors[result.subscription_id] = result.error;
                errors.push((result.podcast_name || subscription.title || "Podcast") + ": " + result.error);
            } else {
                delete podcastRefreshErrors[result.subscription_id];
                podcastEpisodesBySubscription[result.subscription_id] = Array.isArray(result.episodes)
                    ? result.episodes
                    : [];
            }
        });
        await syncPodcastArtworkMetadata();
        renderPodcastSubscriptions();
        if (selectedPodcastSubscriptionId) {
            if (Object.prototype.hasOwnProperty.call(podcastEpisodesBySubscription, selectedPodcastSubscriptionId)) {
                renderPodcastEpisodes(
                    selectedPodcastSubscriptionId,
                    podcastEpisodesBySubscription[selectedPodcastSubscriptionId]
                );
            } else if (podcastRefreshErrors[selectedPodcastSubscriptionId]) {
                showEpisodeMessage("Episodes could not be refreshed. See the podcast refresh status above.");
            }
        }

        if (errors.length) {
            setPodcastMessage(
                "Refreshed " + data.refreshed + " podcast" + (data.refreshed === 1 ? "" : "s")
                    + ". Feed errors: " + errors.join("; "),
                "warning"
            );
        } else {
            setPodcastMessage(
                results.length ? "All " + results.length + " podcast feeds refreshed successfully." : "No podcasts to refresh.",
                "success"
            );
        }
    } catch (error) {
        setPodcastMessage(error.message || "Could not refresh podcast feeds.", "error");
    } finally {
        podcastRefreshInProgress = false;
        button.textContent = "Refresh Podcasts";
        updatePodcastRefreshButtons();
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
        renderNowPlaying(latestStatusData);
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

function setMainView(viewName, focusSearch = false) {
    const isStations = viewName === "stations";
    document.getElementById("player-view").hidden = isStations;
    document.getElementById("stations-view").hidden = !isStations;
    document.getElementById("player-tab").setAttribute("aria-selected", String(!isStations));
    document.getElementById("stations-tab").setAttribute("aria-selected", String(isStations));
    document.getElementById("player-tab").tabIndex = isStations ? -1 : 0;
    document.getElementById("stations-tab").tabIndex = isStations ? 0 : -1;
    document.getElementById("player-tab").classList.toggle("is-active", !isStations);
    document.getElementById("stations-tab").classList.toggle("is-active", isStations);
    if (focusSearch) document.getElementById("station-search").focus();
}

function handleMainTabKeydown(event) {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const stationsSelected = event.currentTarget.id === "stations-tab";
    const nextView = event.key === "Home" ? "player"
        : event.key === "End" ? "stations"
        : (stationsSelected ? "player" : "stations");
    setMainView(nextView);
    document.getElementById(nextView === "stations" ? "stations-tab" : "player-tab").focus();
}

document.getElementById("podcast-form").addEventListener("submit", addPodcast);
document.querySelector(".station-list").addEventListener("click", (event) => {
    const button = event.target.closest(".station-card[data-station-id]");
    if (button && !button.disabled) selectStation(button);
});
document.getElementById("station-search-form").addEventListener("submit", searchStations);
document.getElementById("player-tab").addEventListener("click", () => setMainView("player"));
document.getElementById("stations-tab").addEventListener("click", () => setMainView("stations", true));
document.getElementById("player-tab").addEventListener("keydown", handleMainTabKeydown);
document.getElementById("stations-tab").addEventListener("keydown", handleMainTabKeydown);
document.getElementById("station-search-results").addEventListener("click", stationAction);
document.getElementById("station-favorites").addEventListener("click", stationAction);
document.getElementById("refresh-podcasts").addEventListener("click", refreshPodcastSubscriptions);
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
loadStationFavorites();
