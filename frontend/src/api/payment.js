import React from 'react';
import { createRoot } from 'react-dom/client';
import { apiUrl } from './client';
import SandboxCheckoutModal from '../components/SandboxCheckoutModal';

/**
 * Yatra Payment Gateway Service
 *
 * Uses official Razorpay Checkout when server credentials are configured.
 * In sandbox fallback mode, mounts an XSS-safe React modal (SandboxCheckoutModal)
 * and verifies HMAC-SHA256 signatures against /api/payments/verify.
 */

let activeModalRoot = null;
let activeModalHost = null;

function unmountSandboxModal() {
  if (activeModalRoot) {
    try {
      activeModalRoot.unmount();
    } catch {
      // ignore
    }
    activeModalRoot = null;
  }
  if (activeModalHost) {
    activeModalHost.remove();
    activeModalHost = null;
  }
}

async function computeHmacSha256(secret, message) {
  if (typeof window !== 'undefined' && window.crypto?.subtle) {
    const enc = new TextEncoder();
    const key = await window.crypto.subtle.importKey(
      'raw',
      enc.encode(secret),
      { name: 'HMAC', hash: 'SHA-256' },
      false,
      ['sign']
    );
    const sigBuf = await window.crypto.subtle.sign('HMAC', key, enc.encode(message));
    return Array.from(new Uint8Array(sigBuf))
      .map((b) => b.toString(16).padStart(2, '0'))
      .join('');
  }
  throw new Error('Web Crypto API is required for sandbox HMAC signing.');
}

async function paymentApiRequest(path, body) {
  const token = localStorage.getItem('yatra_token');
  if (!token) throw new Error('Sign in to start checkout.');
  const res = await fetch(apiUrl(path), {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(body),
  });
  const text = await res.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!res.ok) {
    const msg =
      typeof data?.detail === 'string'
        ? data.detail
        : data?.detail?.message || data?.message || `Payment request failed (${res.status})`;
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return data;
}

export async function openRazorpayCheckout({
  amountInr,
  title,
  description,
  customerName = 'Traveler',
  customerEmail = '',
  tripId = null,
  itineraryId = null,
  conversationId = null,
  purpose = 'ITINERARY_BOOKING',
  payeeUserId = null,
  executeBooking = true,
  onSuccess,
  onFailure,
  onDismiss,
}) {
  let backendOrder = null;
  if (tripId) {
    try {
      backendOrder = await paymentApiRequest('/api/payments/orders', {
        trip_id: Number(tripId),
        itinerary_id: itineraryId ? Number(itineraryId) : null,
        conversation_id: conversationId ? Number(conversationId) : null,
        amount_inr: amountInr ? Number(amountInr) : null,
        purpose,
        description: description || title || '',
        payee_user_id: payeeUserId ? Number(payeeUserId) : null,
      });
    } catch (err) {
      onFailure?.({ code: 'ORDER_ERROR', description: err.message });
      return;
    }
  }

  if (backendOrder && !backendOrder.sandbox_mode) {
    if (!window.Razorpay) {
      onFailure?.({ description: 'Razorpay Checkout could not load. Check your connection and try again.' });
      return;
    }
    try {
      const checkout = new window.Razorpay({
        key: backendOrder.key_id,
        order_id: backendOrder.order_id,
        amount: backendOrder.amount_paise,
        currency: backendOrder.currency,
        name: backendOrder.gateway_mode === 'test' ? 'Yatra · Razorpay Test Mode' : 'Yatra',
        description: description || title,
        prefill: backendOrder.gateway_mode === 'test' ? {} : { name: customerName, email: customerEmail },
        modal: { ondismiss: onDismiss },
        handler: async (receipt) => {
          let result;
          try {
            result = await paymentApiRequest('/api/payments/verify', {
              ...receipt,
              execute_booking: executeBooking,
            });
          } catch (err) {
            onFailure?.({ description: err.message });
            return;
          }
          onSuccess?.({
            payment_id: receipt.razorpay_payment_id,
            order_id: backendOrder.order_id,
            amount_inr: backendOrder.amount_inr,
            verified_by_backend: true,
            backend_result: result,
            gateway_mode: backendOrder.gateway_mode,
          });
        },
      });
      checkout.on('payment.failed', (response) => {
        onFailure?.({ description: response.error?.description || 'Razorpay declined this payment attempt.' });
      });
      checkout.open();
    } catch (err) {
      onFailure?.({ description: err.message || 'Could not open Razorpay Checkout.' });
    }
    return;
  }

  unmountSandboxModal();
  const host = document.createElement('div');
  host.id = 'yatra-payment-modal-root';
  document.body.appendChild(host);
  const root = createRoot(host);
  activeModalHost = host;
  activeModalRoot = root;

  const handleConfirm = async (methodName, prefix) => {
    const randSuffix = Math.random().toString(36).substring(2, 10).toUpperCase();
    const paymentId = `${prefix}${randSuffix}`;
    const orderId = backendOrder?.order_id || `order_rzp_${randSuffix}`;
    const secret = backendOrder?.sandbox_hmac_key || 'yatra_rzp_test';
    let verifiedPayload = null;
    let signature = '';

    try {
      signature = await computeHmacSha256(secret, `${orderId}|${paymentId}`);
      if (backendOrder?.order_id) {
        verifiedPayload = await paymentApiRequest('/api/payments/verify', {
          razorpay_order_id: orderId,
          razorpay_payment_id: paymentId,
          razorpay_signature: signature,
          payment_method: methodName,
          execute_booking: executeBooking,
        });
      }
    } catch (err) {
      unmountSandboxModal();
      onFailure?.({ code: 'VERIFY_FAILED', description: err.message || 'Payment verification failed.' });
      return;
    }

    unmountSandboxModal();
    onSuccess?.({
      payment_id: paymentId,
      order_id: orderId,
      signature,
      amount_inr: backendOrder?.amount_inr ?? amountInr,
      method: methodName,
      verified_by_backend: Boolean(verifiedPayload),
      backend_result: verifiedPayload,
    });
  };

  const handleFail = async (reason) => {
    unmountSandboxModal();
    if (backendOrder?.order_id) {
      try {
        await paymentApiRequest('/api/payments/fail', {
          razorpay_order_id: backendOrder.order_id,
          reason,
        });
      } catch {
        // ignore network error on simulated decline reporting
      }
    }
    onFailure?.({ code: 'PAYMENT_DECLINED', description: reason });
  };

  const handleDismiss = () => {
    unmountSandboxModal();
    onDismiss?.();
  };

  root.render(
    React.createElement(SandboxCheckoutModal, {
      amountInr: backendOrder?.amount_inr ?? amountInr,
      title,
      description,
      customerName,
      customerEmail,
      onConfirm: handleConfirm,
      onFail: handleFail,
      onDismiss: handleDismiss,
    })
  );
}
