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

async function loadPodcastSubscriptions(selectedId = "") {
    const select = document.getElementById("podcast-select");
    const refreshButton = document.getElementById("refresh-episodes");
    select.disabled = true;
    refreshButton.disabled = true;

    try {
        const response = await fetch("/api/podcasts/subscriptions");
        const data = await readApiResponse(response, "Could not load podcast subscriptions.");
        const subscriptions = Array.isArray(data.subscriptions) ? data.subscriptions : [];

        select.replaceChildren();
        const placeholder = document.createElement("option");
        placeholder.value = "";
        placeholder.textContent = subscriptions.length ? "Choose a podcast" : "No podcasts added yet";
        select.append(placeholder);

        subscriptions.forEach((subscription) => {
            const option = document.createElement("option");
            option.value = subscription.id;
            option.textContent = subscription.title || subscription.feed_url || "Untitled podcast";
            select.append(option);
        });

        select.disabled = subscriptions.length === 0;
        const selectedSubscription = subscriptions.find((item) => item.id === selectedId);
        if (selectedSubscription) {
            select.value = selectedSubscription.id;
        } else if (subscriptions.length) {
            select.value = subscriptions[0].id;
        }

        refreshButton.disabled = !select.value;
        if (select.value) {
            await loadPodcastEpisodes(select.value);
        } else {
            showEpisodeMessage("Add a podcast to see its episodes here.");
        }
    } catch (error) {
        select.replaceChildren();
        const option = document.createElement("option");
        option.value = "";
        option.textContent = "Could not load podcasts";
        select.append(option);
        select.disabled = true;
        showEpisodeMessage("Podcast subscriptions could not be loaded.");
        setPodcastMessage(error.message || "Could not load podcast subscriptions.", "error");
    }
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
        refreshButton.disabled = !document.getElementById("podcast-select").value;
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
    } catch (error) {
        setPodcastMessage(error.message || "Could not start this episode.", "error");
    } finally {
        buttons.forEach((item, index) => { item.disabled = originalDisabledStates[index]; });
        button.textContent = "Play";
    }
}

document.getElementById("podcast-form").addEventListener("submit", addPodcast);
document.getElementById("podcast-select").addEventListener("change", (event) => {
    setPodcastMessage("");
    loadPodcastEpisodes(event.currentTarget.value);
});
document.getElementById("refresh-episodes").addEventListener("click", () => {
    loadPodcastEpisodes(document.getElementById("podcast-select").value);
});
document.getElementById("podcast-episodes").addEventListener("click", (event) => {
    const button = event.target.closest(".episode-play");
    if (button && !button.disabled) {
        playPodcastEpisode(button);
    }
});

loadPodcastSubscriptions();
