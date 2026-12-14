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
