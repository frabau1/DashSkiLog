window.skiMapFunctions = {
    pointToLayer: function (feature, latlng, context) {
        const props = feature.properties || {};
        const hideout = context.hideout || {};
        const visited = hideout.layerType === 'visited';
        const layerColors = {visited: '#1948dc', operating: 'orange', proposed: 'hotpink'};
        const color = layerColors[hideout.layerType] || hideout.color;
        const radius = visited ? Math.max(3, (Number(props.count) || 0) * 2) : 5;
        return L.circleMarker(latlng, {
            radius: radius,
            color: color,
            fillColor: color,
            fillOpacity: 0.82,
            weight: 1
        });
    },

    filterByElevation: function (feature, context) {
        const properties = feature.properties || {};
        const hideout = context.hideout || {};
        const raw = properties['Total elevation (ft)'];
        const elevation = Number(raw);
        if (raw === null || raw === undefined || raw === '' || !Number.isFinite(elevation)) {
            return hideout.includeMissing !== false;
        }
        return elevation >= hideout.min && elevation <= hideout.max;
    },

    onEachFeature: function (feature, layer, context) {
        const props = feature.properties || {};
        const hideout = context.hideout || {};
        const tooltip = document.createElement('table');
        tooltip.className = 'ski-map-tooltip';
        const fields = hideout.layerType === 'visited'
            ? ['Resort', 'status', 'Total elevation (ft)', 'count', 'first', 'last', 'With']
            : ['Resort', 'status', 'Total elevation (ft)'];
        fields.forEach(function (field) {
            const value = props[field];
            if (value === null || value === undefined || value === '') return;
            const row = tooltip.insertRow();
            const label = row.insertCell();
            const content = row.insertCell();
            label.textContent = field;
            content.textContent = Array.isArray(value) ? value.join(', ') : String(value);
        });
        layer.bindTooltip(tooltip, {sticky: true, className: 'ski-map-tooltip-wrap'});

        if (hideout.layerType !== 'operating') return;
        const popup = document.createElement('div');
        const title = document.createElement('strong');
        title.textContent = props.Resort || 'Resort';
        popup.appendChild(title);
        const elevationLine = document.createElement('div');
        const elevation = Number(props['Total elevation (ft)']);
        elevationLine.textContent = Number.isFinite(elevation)
            ? 'Total elevation: ' + elevation.toLocaleString() + ' ft vertical drop'
            : 'Total elevation: unavailable';
        popup.appendChild(elevationLine);

        const addButton = document.createElement('button');
        addButton.type = 'button';
        addButton.textContent = 'Add to wishlist';
        addButton.style.cssText = 'display:block;margin-top:6px';
        const result = document.createElement('div');
        result.style.marginTop = '5px';
        popup.appendChild(addButton);
        popup.appendChild(result);
        addButton.addEventListener('click', async function () {
            const password = window.prompt('Enter the Manage Entries password:');
            if (password === null) return;
            addButton.disabled = true;
            try {
                const response = await fetch('/wishlist/add-from-map', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({resortId: props.ResortKey, featureId: props.id, password: password})
                });
                const payload = await response.json();
                if (!response.ok) throw new Error(payload.error || 'Wishlist update failed.');
                result.textContent = payload.message;
                addButton.textContent = 'Added';
                layer.setStyle({color: 'red', fillColor: 'red', fillOpacity: 0.95, weight: 2});
            } catch (error) {
                result.textContent = error.message;
                addButton.disabled = false;
            }
        });
        layer.bindPopup(popup);
    }
};
