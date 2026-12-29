import { apiRequest } from './client';

/**
 * Checkout. With Razorpay keys on the server this opens Razorpay's own window.
 * Without them it opens a clearly labelled practice checkout, where no money moves.
 * The server decides the amount and checks every receipt before anything is recorded.
 */
export async function openRazorpayCheckout({
  amountInr,
  title,
  description,
  customerName,
  customerEmail,
  tripId,
  itineraryId = null,
  conversationId = null,
  purpose = 'ITINERARY_BOOKING',
  payeeUserId = null,
  onSuccess,
  onFailure,
  onDismiss,
}) {
  const executeBooking = purpose === 'ITINERARY_BOOKING';
  let order;
  try {
    order = await apiRequest('/api/payments/orders', {
      method: 'POST',
      body: JSON.stringify({
        trip_id: Number(tripId),
        itinerary_id: itineraryId ? Number(itineraryId) : null,
        conversation_id: conversationId ? Number(conversationId) : null,
        amount_inr: amountInr ? Number(amountInr) : null,
        purpose,
        description: description || title || '',
        payee_user_id: payeeUserId ? Number(payeeUserId) : null,
      }),
    });
  } catch (err) {
    onFailure?.({ description: err.message, pgDetail: err.pgDetail });
    return;
  }

  async function verify(receipt, method) {
    try {
      const result = await apiRequest('/api/payments/verify', {
        method: 'POST',
        body: JSON.stringify({ ...receipt, payment_method: method, execute_booking: executeBooking }),
      });
      await onSuccess?.({
        payment_id: receipt.razorpay_payment_id,
        amount_inr: order.amount_inr,
        backend_result: result,
        gateway_mode: order.gateway_mode,
      });
    } catch (err) {
      onFailure?.({ description: err.message, pgDetail: err.pgDetail });
    }
  }

  const decline = (reason) =>
    apiRequest('/api/payments/fail', {
      method: 'POST',
      body: JSON.stringify({ razorpay_order_id: order.order_id, reason }),
    }).catch(() => {});

  if (order.sandbox_mode) {
    openPracticeCheckout({ order, title, verify, decline, onFailure, onDismiss });
    return;
  }

  if (!window.Razorpay) {
    onFailure?.({ description: 'Razorpay could not load. Check your connection and try again.' });
    return;
  }
  const isTest = order.gateway_mode === 'test';
  const checkout = new window.Razorpay({
    key: order.key_id,
    order_id: order.order_id,
    amount: order.amount_paise,
    currency: order.currency,
    name: isTest ? 'Yatra (test payment)' : 'Yatra',
    description: description || title,
    prefill: isTest ? {} : { name: customerName, email: customerEmail },
    modal: { ondismiss: onDismiss },
    handler: (receipt) => verify(receipt, 'RAZORPAY'),
  });
  // Razorpay keeps its window open after a decline so the person can try another method.
  checkout.on('payment.failed', (response) => {
    onFailure?.({ description: response.error?.description || 'Razorpay declined this payment.' });
  });
  checkout.open();
}

async function practiceSignature(secret, message) {
  if (!window.crypto?.subtle) throw new Error('Practice checkout needs a page served from localhost or https.');
  const enc = new TextEncoder();
  const key = await window.crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const bytes = await window.crypto.subtle.sign('HMAC', key, enc.encode(message));
  return Array.from(new Uint8Array(bytes), (b) => b.toString(16).padStart(2, '0')).join('');
}

function openPracticeCheckout({ order, title, verify, decline, onFailure, onDismiss }) {
  document.getElementById('yatra-practice-checkout')?.remove();
  const dialog = document.createElement('dialog');
  dialog.id = 'yatra-practice-checkout';
  dialog.className = 'w-full max-w-sm m-auto rounded-2xl border border-hairline p-6 text-black shadow-2xl backdrop:bg-black/60';
  dialog.innerHTML = `
    <h2 class="text-lg font-bold">Practice checkout</h2>
    <p class="mt-1 text-xs text-black/60">No real money moves. Add Razorpay test keys on the server to use Razorpay's own window.</p>
    <p data-title class="mt-4 text-sm font-semibold"></p>
    <p data-amount class="text-3xl font-bold"></p>
    <label class="mt-4 block text-xs font-semibold">Pay with
      <select data-method class="field-input mt-1">
        <option value="UPI (practice)">UPI</option>
        <option value="Card (practice)">Card</option>
        <option value="Net banking (practice)">Net banking</option>
      </select>
    </label>
    <div class="mt-5 grid gap-2">
      <button type="button" data-pay class="btn-success w-full">Approve payment</button>
      <button type="button" data-decline class="btn-secondary w-full">Decline payment</button>
      <button type="button" data-cancel class="py-1 text-xs text-black/60 underline">Cancel</button>
    </div>`;
  const part = (name) => dialog.querySelector(`[data-${name}]`);
  part('title').textContent = title || 'Trip payment';
  part('amount').textContent = `₹${Number(order.amount_inr).toLocaleString('en-IN')}`;

  const close = () => {
    dialog.close();
    dialog.remove();
  };
  part('pay').onclick = async () => {
    part('pay').disabled = true;
    part('decline').disabled = true;
    part('pay').textContent = 'Checking payment…';
    const paymentId = `pay_practice_${crypto.randomUUID?.().slice(0, 12) || Date.now()}`;
    try {
      const signature = await practiceSignature(order.sandbox_hmac_key, `${order.order_id}|${paymentId}`);
      await verify(
        { razorpay_order_id: order.order_id, razorpay_payment_id: paymentId, razorpay_signature: signature },
        part('method').value
      );
    } catch (err) {
      onFailure?.({ description: err.message });
    }
    close();
  };
  part('decline').onclick = async () => {
    close();
    await decline('Declined in practice checkout');
    onFailure?.({ description: 'Payment declined. Nothing was charged or booked.' });
  };
  part('cancel').onclick = () => {
    close();
    onDismiss?.();
  };
  dialog.addEventListener('cancel', () => {
    dialog.remove();
    onDismiss?.();
  });
  document.body.appendChild(dialog);
  dialog.showModal();
}
