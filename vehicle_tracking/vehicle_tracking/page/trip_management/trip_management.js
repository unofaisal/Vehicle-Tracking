frappe.pages['trip-management'].on_page_load = function (wrapper) {
    const API = 'vehicle_tracking.vehicle_tracking.page.trip_management.trip_management.';
    const esc = (v) => frappe.utils.escape_html(v == null ? '' : String(v));

    const page = frappe.ui.make_app_page({
        parent: wrapper,
        title: __('Trip Management'),
        single_column: true
    });
    // All lookups are scoped to this page: other pages reuse ids such as
    // #vehicle-select and #trip-results-container, and Frappe keeps visited pages
    // in the document, so an unscoped lookup could hit the wrong page.
    const $main = $(page.main);
    page.set_primary_action(__('Refresh'), () => load_trips(), 'refresh');

    $(frappe.render_template('trip_management', {})).appendTo(page.main);

    const $vehicle = $main.find('#vehicle-select');
    const $status = $main.find('#trip-status-select');
    const $date = $main.find('#trip-date-select');
    const $results = $main.find('#trip-results-container');

    let requestSeq = 0;   // lets us ignore a slow response that arrives after a newer one

    // ---------- Filters ----------
    frappe.call({
        method: 'frappe.client.get_list',
        args: { doctype: 'Vehicle', fields: ['name'], limit_page_length: 0, order_by: 'name asc' },
        callback: function (r) {
            const current = $vehicle.val();
            (r.message || []).forEach(v => $vehicle.append(`<option value="${esc(v.name)}">${esc(v.name)}</option>`));
            $vehicle.val(current);
        }
    });

    // Every filter reloads using the same current values, so the date is never dropped.
    $vehicle.on('change', () => load_trips());
    $status.on('change', () => load_trips());
    $date.on('change', () => load_trips());
    $main.find('#trip-date-clear').on('click', function () {
        $date.val('');
        load_trips();
    });

    // ---------- Data ----------
    function load_trips() {
        const seq = ++requestSeq;
        $results.html(`<p class="text-muted">${__('Loading trips...')}</p>`);

        frappe.call({
            method: API + 'get_trips_by_vehicle',
            args: {
                vehicle_name: $vehicle.val() || 'All',
                trip_status: $status.val(),
                trip_date: $date.val() || ''
            },
            callback: function (r) {
                if (seq !== requestSeq) return;                 // a newer request is in flight
                const data = (r.message && r.message.trips) || {};
                const running = (r.message && r.message.running) || {};
                render_trips(data, running);
            },
            error: function () {
                if (seq !== requestSeq) return;
                $results.html(`<p class="text-danger">${__('Could not load trips.')}
                    <a href="#" class="vt-retry">${__('Try again')}</a></p>`);
            }
        });
    }

    $results.on('click', '.vt-retry', function (e) { e.preventDefault(); load_trips(); });

    function empty_message() {
        const parts = [`${__($status.val())} ${__('trips')}`];
        if ($vehicle.val() && $vehicle.val() !== 'All') parts.push(`${__('for')} ${esc($vehicle.val())}`);
        if ($date.val()) parts.push(`${__('on')} ${esc($date.val())}`);
        return `${__('No')} ${parts.join(' ')} ${__('found.')}`;
    }

    // ---------- Rendering ----------
    function render_trips(data, runningMap) {
        const vehicles = Object.keys(data);
        if (!vehicles.length) {
            $results.html(`<p class="text-muted">${empty_message()}</p>`);
            return;
        }

        let rows = '';
        vehicles.forEach(vehicle => {
            const vehicleHasRunningTrip = runningMap[vehicle] === true;

            data[vehicle].forEach(trip => {
                let deliveryHtml = '', buttonHtml = '', timeHtml = '', locationHtml = '';

                (trip.delivery_id || []).forEach(id => {
                    const isCompleted = (trip.completed_delivery_ids || []).includes(id);
                    const timeTaken = (trip.delivery_times || {})[id] || '';
                    const location = (trip.delivery_locations || {})[id] || '';

                    deliveryHtml += `<div class="delivery-cell delivery-id" data-delivery="${esc(id)}">${esc(id)}</div>`;
                    locationHtml += `<div class="delivery-cell">${esc(location)}</div>`;
                    buttonHtml += `
                        <div class="delivery-action">
                            <img src="/assets/vehicle_tracking/icons/complete.png" style="width:18px; height:18px;">
                            <button class="btn delivery-btn ${isCompleted ? 'btn-success' : 'btn-info'} complete-delivery-btn"
                                    data-delivery="${esc(id)}" ${isCompleted ? 'disabled' : ''}>
                                ${isCompleted ? __('Completed') : __('Mark Completed')}
                            </button>
                        </div>`;
                    timeHtml += `<div class="delivery-time" data-delivery="${esc(id)}">${isCompleted ? esc(timeTaken) : ''}</div>`;
                });

                let startClass = 'btn-primary', stopClass = 'btn-primary';
                let startDisabled = '', stopDisabled = '';

                if (trip.status === 'Scheduled') {
                    // A vehicle can only run one trip at a time.
                    startDisabled = vehicleHasRunningTrip ? 'disabled' : '';
                    stopDisabled = 'disabled';
                } else if (trip.status === 'In-Transit') {
                    startDisabled = 'disabled';
                    startClass = 'btn-success';
                } else {   // Completed
                    startDisabled = 'disabled';
                    stopDisabled = 'disabled';
                    stopClass = 'btn-danger';
                }

                rows += `<tr data-trip="${esc(trip.trip_id)}" data-status="${esc(trip.status)}">
                    <td class="text-center">
                        <div class="d-flex flex-column align-items-center">
                            <button class="btn btn-sm rounded-circle action-btn start-trip-btn ${startClass}"
                                    data-trip="${esc(trip.trip_id)}" title="${__('Start Trip')}" ${startDisabled}>&#9654;</button><br>
                            <button class="btn btn-sm rounded-circle action-btn stop-trip-btn ${stopClass}"
                                    data-trip="${esc(trip.trip_id)}" title="${__('End Trip')}" ${stopDisabled}>&#9632;</button>
                        </div>
                    </td>
                    <td>${esc(vehicle)}</td>
                    <td>${esc(trip.status)}</td>
                    <td>${esc(trip.trip_id)}</td>
                    <td>${esc(trip.date)}</td>
                    <td><div class="multi-col">${deliveryHtml}</div></td>
                    <td><div class="multi-col">${locationHtml}</div></td>
                    <td><div class="multi-col">${buttonHtml}</div></td>
                    <td><div class="multi-col">${timeHtml}</div></td>
                </tr>`;
            });
        });

        $results.html(`
            <div class="vt-table-scroll">
                <table class="table table-bordered">
                    <thead><tr>
                        <th>${__('Action')}</th><th>${__('Vehicle')}</th><th>${__('Trip Status')}</th>
                        <th>${__('Trip ID')}</th><th>${__('Trip Date')}</th><th>${__('Delivery IDs')}</th>
                        <th>${__('Location')}</th><th>${__('Change Delivery Status')}</th><th>${__('Time Taken')}</th>
                    </tr></thead>
                    <tbody>${rows}</tbody>
                </table>
            </div>`);
    }

    // ---------- Actions (bound once, delegated) ----------
    $results.on('click', '.complete-delivery-btn', function (event) {
        event.preventDefault();
        const $btn = $(this);
        const deliveryId = $btn.data('delivery');
        const $row = $btn.closest('tr');

        if ($row.data('status') !== 'In-Transit') {
            frappe.msgprint({ title: __('Trip Not Started'), indicator: 'red', message: __('Please start the trip first.') });
            return;
        }

        frappe.confirm(__('Do you really want to mark this delivery as completed?'), function () {
            $btn.prop('disabled', true).text(__('Saving...'));       // prevents a double click
            frappe.call({
                method: API + 'mark_delivery_completed',
                args: { delivery_id: deliveryId },
                callback: function (res) {
                    if (res.message && res.message.success) {
                        const timeTaken = res.message.time_taken;
                        frappe.show_alert({ message: __('Delivery {0} Completed in {1}', [deliveryId, timeTaken]), indicator: 'green' }, 5);
                        $btn.text(__('Completed')).removeClass('btn-info').addClass('btn-success').prop('disabled', true);
                        $row.find('.delivery-time').filter(function () { return $(this).data('delivery') === deliveryId; }).text(timeTaken);
                    } else {
                        $btn.prop('disabled', false).text(__('Mark Completed'));
                    }
                },
                error: function () {
                    $btn.prop('disabled', false).text(__('Mark Completed'));   // the server message is shown by Frappe
                }
            });
        });
    });

    $results.on('click', '.start-trip-btn', function () {
        const tripId = $(this).data('trip');
        frappe.confirm(__('Do you really want to start this trip?'), function () {
            frappe.call({
                method: API + 'update_trip_status',
                args: { trip_id: tripId, status: 'In-Transit' },
                callback: function (res) {
                    if (res.message && res.message.success) {
                        frappe.show_alert({ message: __('Trip {0} Started', [tripId]), indicator: 'green' }, 5);
                    }
                    load_trips();
                },
                error: () => load_trips()
            });
        });
    });

    $results.on('click', '.stop-trip-btn', function () {
        const tripId = $(this).data('trip');
        const $row = $(this).closest('tr');

        const deliveries = $row.find('.delivery-id').map(function () { return $(this).data('delivery'); }).get();
        const completed = $row.find('.complete-delivery-btn:disabled').map(function () { return $(this).data('delivery'); }).get();
        const pending = deliveries.filter(d => !completed.includes(d));

        if (!pending.length) {
            frappe.confirm(__('Do you really want to complete this trip?'), function () {
                frappe.call({
                    method: API + 'update_trip_status',
                    args: { trip_id: tripId, status: 'Completed' },
                    callback: function (res) {
                        if (res.message && res.message.success) {
                            frappe.show_alert({ message: __('Trip {0} Completed', [tripId]), indicator: 'green' }, 5);
                        }
                        load_trips();
                    },
                    error: () => load_trips()
                });
            });
            return;
        }

        // Pending deliveries: ask why before closing the trip.
        frappe.prompt([{
            label: __('Reason for NOT completing Delivery(s): {0}', [pending.join(', ')]),
            fieldname: 'reason',
            fieldtype: 'Small Text',
            reqd: 1
        }], function (values) {
            frappe.call({
                method: API + 'store_incomplete_delivery_reason',
                args: { trip_id: tripId, pending_deliveries: pending, reason: values.reason },
                callback: function (r) {
                    if (r.message && r.message.success === true) {
                        frappe.show_alert({ message: __('Trip {0} Completed with Pending Deliveries Saved', [tripId]), indicator: 'green' }, 5);
                    }
                    load_trips();
                },
                error: () => load_trips()
            });
        }, __('Pending Deliveries'), __('Save'));
    });

    load_trips();
};
