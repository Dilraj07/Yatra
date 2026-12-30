import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Calendar, Lock, Plus, RefreshCw, Sparkles } from 'lucide-react';
import { chatApi, getActiveChatUser, getChatAuthToken } from '../api/chatApi';
import { openRazorpayCheckout } from '../api/payment';
import { fmtDateRange, inr } from '../utils/format';
import { ChatRealtimeClient } from '../api/chatRealtime';
import ChatWindow from './chat/ChatWindow';
import ContextDrawer from './chat/ContextDrawer';
import ConversationSidebar from './chat/ConversationSidebar';
import {
  ForwardMessageModal,
  InvitationsModal,
  NewConversationModal,
} from './chat/GroupModals';

export default function TripChatHub({
  activeTripId,
  setActiveTripId,
  tripId: tripIdProp,
  trips = [],
  tripDetail,
  itineraries = [],
  currentUser,
  onOpenAuth,
  onNavigateTab,
  onRefresh,
  onItinerarySynced,
  externalNavTarget,
  onNotificationStateChange,
}) {
  const tripId = activeTripId ?? tripIdProp;
  const token = getChatAuthToken();
  const activeUser = currentUser?.user_id ? currentUser : getActiveChatUser();
  const currentUserId = activeUser?.user_id || activeUser?.sub || null;

  const [conversations, setConversations] = useState([]);
  const [activeConvId, setActiveConvId] = useState(null);
  const [mobileShowChat, setMobileShowChat] = useState(false);

  const [convDetail, setConvDetail] = useState(null);
  const [members, setMembers] = useState([]);
  const [myMembership, setMyMembership] = useState(null);
  const [messages, setMessages] = useState([]);
  const [hasOlderMessages, setHasOlderMessages] = useState(false);
  const [loadingOlderMessages, setLoadingOlderMessages] = useState(false);
  const [tasks, setTasks] = useState([]);
  const [groupInvitations, setGroupInvitations] = useState([]);
  const [myInvitations, setMyInvitations] = useState([]);
  const [platformUsers, setPlatformUsers] = useState([]);
  const [onlineUserIds, setOnlineUserIds] = useState([]);

  const [typingMap, setTypingMap] = useState({});
  const typingTimersRef = useRef({});

  const [searchQuery, setSearchQuery] = useState('');
  const [onlyPinned, setOnlyPinned] = useState(false);
  const [onlyBookmarked, setOnlyBookmarked] = useState(false);
  const [threadRootId, setThreadRootId] = useState(null);

  const [drawerTab, setDrawerTab] = useState(null);
  const [showSidebar, setShowSidebar] = useState(true);
  const [newTaskTrigger, setNewTaskTrigger] = useState(0);
  const [focusedTaskId, setFocusedTaskId] = useState(null);
  const [planSnapshot, setPlanSnapshot] = useState(null);
  const canFinalizePlan = Number(currentUserId) === Number(planSnapshot?.trip?.organizer_id);
  const [planActions, setPlanActions] = useState([]);
  const [busyPlanActionId, setBusyPlanActionId] = useState(null);
  const [showNewModal, setShowNewModal] = useState(false);
  const [inviteCode, setInviteCode] = useState(() => new URLSearchParams(window.location.search).get('invite') || '');
  const [showInvitesModal, setShowInvitesModal] = useState(false);
  const [forwardMsg, setForwardMsg] = useState(null);

  const [realtimeStatus, setRealtimeStatus] = useState('disconnected');
  const [summarizingTop, setSummarizingTop] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');
  const [noticeMsg, setNoticeMsg] = useState('');
  const noticeTimeoutRef = useRef(null);

  useEffect(() => () => clearTimeout(noticeTimeoutRef.current), []);

  // Refs keep live callback identity stable so realtime socket never loops/reconnects
  const liveClientRef = useRef(null);
  const activeConvIdRef = useRef(null);
  const lastMsgIdRef = useRef(0);
  const messageListRequestRef = useRef(0);
  const isFilteredRef = useRef(false);
  isFilteredRef.current = Boolean(searchQuery || onlyPinned || onlyBookmarked || threadRootId);
  const lastSyncedTripIdRef = useRef(null);
  const onNotifChangeRef = useRef(onNotificationStateChange);
  const onItinerarySyncedRef = useRef(onItinerarySynced);
  const onRefreshRef = useRef(onRefresh);

  onNotifChangeRef.current = onNotificationStateChange;
  onItinerarySyncedRef.current = onItinerarySynced;
  onRefreshRef.current = onRefresh;

  useEffect(() => {
    activeConvIdRef.current = activeConvId;
  }, [activeConvId]);

  useEffect(() => {
    lastMsgIdRef.current = messages.length > 0 ? messages[messages.length - 1].message_id : 0;
  }, [messages]);

  function showError(msg) {
    setErrorMsg(msg || 'Action could not be completed.');
  }

  function showNotice(msg) {
    clearTimeout(noticeTimeoutRef.current);
    setNoticeMsg(msg);
    noticeTimeoutRef.current = setTimeout(() => setNoticeMsg(''), 2500);
  }

  const loadBootstrap = useCallback(async (preferredConvId = null) => {
    if (!getChatAuthToken()) return;
    try {
      const [convRes, invRes, usersRes] = await Promise.all([
        chatApi.listConversations(),
        chatApi.listMyInvitations().catch(() => ({ invitations: [] })),
        chatApi.listPlatformUsers().catch((err) => {
          showError(err.message);
          return [];
        }),
      ]);
      const list = convRes.conversations || [];
      setConversations(list);
      setOnlineUserIds(convRes.online_user_ids || []);
      setMyInvitations(invRes.invitations || []);
      setPlatformUsers(Array.isArray(usersRes) ? usersRes : usersRes.users || []);

      setActiveConvId((prev) => {
        if (preferredConvId && list.some((c) => Number(c.conversation_id) === Number(preferredConvId))) {
          return Number(preferredConvId);
        }
        if (prev && list.some((c) => Number(c.conversation_id) === Number(prev))) {
          return prev;
        }
        const tripMatch = list.find((c) => Number(c.trip_id) === Number(tripId));
        return tripMatch?.conversation_id || list[0]?.conversation_id || null;
      });
    } catch (err) {
      if (err.status !== 401) showError(err.message);
    }
  }, [tripId]);

  const loadNotifications = useCallback(async () => {
    if (!getChatAuthToken()) return;
    try {
      const res = await chatApi.listNotifications();
      onNotifChangeRef.current?.(res.notifications || [], res.unread_count || 0);
    } catch {
      // ignore silently if unauthorized
    }
  }, []);

  const loadBootstrapRef = useRef(loadBootstrap);
  const loadNotificationsRef = useRef(loadNotifications);
  loadBootstrapRef.current = loadBootstrap;
  loadNotificationsRef.current = loadNotifications;

  const loadConversationData = useCallback(async (convId) => {
    if (!convId || !getChatAuthToken()) return;
    const request = ++messageListRequestRef.current;
    setHasOlderMessages(false);
    try {
      const [detailRes, msgRes, taskRes] = await Promise.all([
        chatApi.getConversation(convId),
        chatApi.listMessages(convId, {
          search: searchQuery || undefined,
          only_pinned: onlyPinned || undefined,
          only_bookmarked: onlyBookmarked || undefined,
          thread_root_id: threadRootId || undefined,
          limit: 100,
        }),
        chatApi.listTasks(convId),
      ]);
      if (request !== messageListRequestRef.current || Number(convId) !== Number(activeConvIdRef.current)) return;
      setConvDetail(detailRes.conversation);
      setMyMembership(detailRes.my_membership);
      setMembers(detailRes.members || []);
      if (detailRes.online_user_ids) setOnlineUserIds(detailRes.online_user_ids);

      const loadedMsgs = msgRes.messages || [];
      setMessages(loadedMsgs);
      setHasOlderMessages(Boolean(msgRes.has_more));
      setTasks(taskRes.tasks || []);

      if (detailRes.conversation?.trip_id) {
        const tId = Number(detailRes.conversation.trip_id);
        Promise.all([
          chatApi.getTripPlanSnapshot(tId).catch(() => null),
          chatApi.listPlanActions(convId).catch(() => ({ plan_actions: [] })),
        ]).then(([snap, acts]) => {
          if (request !== messageListRequestRef.current || Number(convId) !== Number(activeConvIdRef.current)) return;
          if (snap) setPlanSnapshot(snap);
          setPlanActions(acts?.plan_actions || []);
        });
      } else {
        setPlanSnapshot(null);
        setPlanActions([]);
      }

      if (loadedMsgs.length > 0 && !searchQuery && !onlyPinned && !onlyBookmarked && !threadRootId) {
        const latestId = loadedMsgs[loadedMsgs.length - 1].message_id;
        chatApi
          .markRead(convId, latestId)
          .then(() => {
            setConversations((prev) =>
              prev.map((c) =>
                Number(c.conversation_id) === Number(convId) ? { ...c, unread_count: 0 } : c
              )
            );
          })
          .catch(() => {});
      }
    } catch (err) {
      if (request === messageListRequestRef.current) showError(err.message);
    }
  }, [searchQuery, onlyPinned, onlyBookmarked, threadRootId]);

  async function loadOlderMessages() {
    if (loadingOlderMessages || !hasOlderMessages || !messages.length) return;
    const conversationId = activeConvId;
    const request = messageListRequestRef.current;
    setLoadingOlderMessages(true);
    try {
      const result = await chatApi.listMessages(conversationId, {
        before_id: messages[0].message_id,
        search: searchQuery,
        only_pinned: onlyPinned,
        only_bookmarked: onlyBookmarked,
        thread_root_id: threadRootId,
        limit: 100,
      });
      if (request !== messageListRequestRef.current || Number(conversationId) !== Number(activeConvIdRef.current)) return;
      setMessages((previous) => {
        const existingIds = new Set(previous.map((message) => message.message_id));
        return [...result.messages.filter((message) => !existingIds.has(message.message_id)), ...previous];
      });
      setHasOlderMessages(result.has_more);
    } catch (err) {
      if (request === messageListRequestRef.current) showError(err.message);
    } finally {
      setLoadingOlderMessages(false);
    }
  }

  const loadDrawerExtras = useCallback(async (convId, tab, membership) => {
    if (!convId || !getChatAuthToken()) return;
    if (tab === 'INFO') {
      const roleRank = { MEMBER: 1, MODERATOR: 2, ADMIN: 3, OWNER: 4 };
      const canManage =
        (roleRank[membership?.role || 'MEMBER'] || 1) >= 3 ||
        Boolean(membership?.can_manage_members);
      if (canManage) {
        chatApi.listGroupInvitations(convId).then((r) => setGroupInvitations(r.invitations || [])).catch(() => {});
      } else {
        setGroupInvitations([]);
      }
    }
  }, []);

  useEffect(() => {
    if (!tripId || conversations.length === 0) return;
    if (Number(lastSyncedTripIdRef.current) === Number(tripId)) return;
    const matched = conversations.find((c) => Number(c.trip_id) === Number(tripId));
    if (matched) {
      lastSyncedTripIdRef.current = Number(tripId);
      if (Number(matched.conversation_id) !== Number(activeConvIdRef.current)) {
        setActiveConvId(matched.conversation_id);
      }
    }
  }, [tripId, conversations]);

  useEffect(() => {
    if (!externalNavTarget?.conversationId) return;
    setActiveConvId(Number(externalNavTarget.conversationId));
    setMobileShowChat(true);
    if (externalNavTarget.taskId) {
      setDrawerTab('TASKS');
      setFocusedTaskId(externalNavTarget.taskId);
    }
  }, [externalNavTarget]);

  // Persistent single realtime connection per signed-in user session
  useEffect(() => {
    if (!token || !currentUserId) return;
    loadBootstrapRef.current();
    loadNotificationsRef.current();

    const client = new ChatRealtimeClient({
      onStatusChange: (status) => {
        setRealtimeStatus(status);
        if (status === 'connected' && activeConvIdRef.current) {
          chatApi.listConversations().then((r) => setConversations(r.conversations || [])).catch(() => {});
          if (!isFilteredRef.current && lastMsgIdRef.current > 0) {
            const conversationId = activeConvIdRef.current;
            const request = messageListRequestRef.current;
            const catchUp = async () => {
              let cursor = lastMsgIdRef.current;
              let hasMore = true;
              while (hasMore) {
                const result = await chatApi.listMessages(conversationId, { after_id: cursor });
                if (activeConvIdRef.current !== conversationId || request !== messageListRequestRef.current || !result.messages.length) return;
                setMessages((previous) => {
                  const merged = new Map(previous.map((message) => [message.message_id, message]));
                  result.messages.forEach((message) => merged.set(message.message_id, message));
                  return [...merged.values()].sort((a, b) => a.message_id - b.message_id);
                });
                cursor = result.messages.at(-1).message_id;
                hasMore = result.has_more;
              }
            };
            catchUp().catch((err) => {
              if (activeConvIdRef.current === conversationId && request === messageListRequestRef.current) showError(err.message);
            });
          }
        }
      },
      onEvent: (event, data) => {
        const cid = Number(data.conversation_id || 0);
        const isCurrent = cid > 0 && cid === Number(activeConvIdRef.current);

        if (event === 'connected' || event === 'presence_updated') {
          if (Array.isArray(data.online_user_ids)) setOnlineUserIds(data.online_user_ids);
          return;
        }

        if (event === 'typing' && cid) {
          const key = `${cid}:${data.user_id}`;
          clearTimeout(typingTimersRef.current[key]);
          setTypingMap((prev) => {
            const group = { ...(prev[cid] || {}) };
            if (data.is_typing) {
              group[data.user_id] = data.full_name || 'Someone';
            } else {
              delete group[data.user_id];
            }
            return { ...prev, [cid]: group };
          });
          if (data.is_typing) {
            typingTimersRef.current[key] = setTimeout(() => {
              setTypingMap((prev) => {
                const group = { ...(prev[cid] || {}) };
                delete group[data.user_id];
                return { ...prev, [cid]: group };
              });
            }, 3200);
          }
          return;
        }

        if (event === 'message_new' && data.message) {
          const msg = data.message;
          if (isCurrent && !isFilteredRef.current) {
            setMessages((prev) => {
              if (prev.some((m) => m.message_id === msg.message_id)) return prev;
              return [...prev, msg];
            });
            if (Number(msg.sender_id) !== Number(currentUserId)) {
              client.sendRead(cid, msg.message_id);
            }
          }
          chatApi.listConversations().then((r) => setConversations(r.conversations || [])).catch(() => {});
          return;
        }

        if (
          (event === 'message_updated' || event === 'message_deleted' || event === 'message_pinned') &&
          data.message
        ) {
          if (isCurrent) {
            setMessages((prev) =>
              prev.map((m) => (m.message_id === data.message.message_id ? data.message : m))
            );
          }
          return;
        }

        if (event === 'receipt_updated' && isCurrent) {
          const readIds = new Set((data.message_ids || []).map(Number));
          setMessages((prev) =>
            prev.map((m) => {
              if (!readIds.has(Number(m.message_id))) return m;
              const stats = m.delivery_stats || {
                recipient_count: 1,
                delivered_count: 1,
                read_count: 0,
                read_by: [],
              };
              const readBy = Array.isArray(stats.read_by) ? [...stats.read_by] : [];
              if (!readBy.some((r) => Number(r.user_id) === Number(data.user_id))) {
                readBy.push({
                  user_id: data.user_id,
                  full_name: data.full_name,
                  read_at: new Date().toISOString(),
                });
              }
              return {
                ...m,
                delivery_stats: {
                  ...stats,
                  read_count: Math.max(Number(stats.read_count || 0), readBy.length),
                  read_by: readBy,
                },
              };
            })
          );
          return;
        }

        if ((event === 'task_new' || event === 'task_updated') && isCurrent) {
          chatApi.listTasks(cid).then((r) => setTasks(r.tasks || [])).catch(() => {});
          return;
        }

        if ((event === 'plan_action_new' || event === 'plan_action_updated') && isCurrent) {
          chatApi.listPlanActions(cid).then((r) => setPlanActions(r.plan_actions || [])).catch(() => {});
          if (data.plan_action?.trip_id) {
            chatApi.getTripPlanSnapshot(data.plan_action.trip_id).then(setPlanSnapshot).catch(() => {});
          }
          return;
        }

        if (event === 'proposal_updated' || event === 'hold_updated' || event === 'payment_updated') {
          if (data.trip_id) {
            chatApi.getTripPlanSnapshot(data.trip_id).then(setPlanSnapshot).catch(() => {});
            onRefreshRef.current?.(data.trip_id);
          }
          return;
        }

        if (
          event === 'conversation_updated' ||
          event === 'membership_updated' ||
          event === 'agent_config_updated'
        ) {
          chatApi.listConversations().then((r) => setConversations(r.conversations || [])).catch(() => {});
          if (isCurrent) {
            chatApi
              .getConversation(cid)
              .then((d) => {
                setConvDetail(d.conversation);
                setMyMembership(d.my_membership);
                setMembers(d.members || []);
                if (d.conversation?.trip_id) {
                  chatApi.getTripPlanSnapshot(d.conversation.trip_id).then(setPlanSnapshot).catch(() => {});
                  onRefreshRef.current?.(d.conversation.trip_id);
                }
              })
              .catch(() => {});
          }
          return;
        }

        if (event === 'invitation_new') {
          chatApi.listMyInvitations().then((r) => setMyInvitations(r.invitations || [])).catch(() => {});
          loadNotificationsRef.current();
          return;
        }

        if (event === 'notification_new' || event === 'notification_refresh') {
          loadNotificationsRef.current();
          return;
        }

        if (event === 'itinerary_updated' && data.trip_id) {
          chatApi.getTripPlanSnapshot(data.trip_id).then(setPlanSnapshot).catch(() => {});
          onItinerarySyncedRef.current?.(data.trip_id, data.leg);
          onRefreshRef.current?.(data.trip_id);
        }
      },
    });

    liveClientRef.current = client;
    client.connect();

    return () => {
      client.disconnect();
      liveClientRef.current = null;
    };
  }, [token, currentUserId]);

  useEffect(() => {
    if (activeConvId && token) {
      loadConversationData(activeConvId);
    }
  }, [activeConvId, token, loadConversationData]);

  useEffect(() => {
    if (token && inviteCode) setShowNewModal(true);
  }, [token, inviteCode]);

  useEffect(() => {
    if (activeConvId && drawerTab && token) {
      loadDrawerExtras(activeConvId, drawerTab, myMembership);
    }
  }, [activeConvId, drawerTab, myMembership, token, loadDrawerExtras]);

  const activeTypingNames = useMemo(() => {
    if (!activeConvId) return [];
    const entries = Object.entries(typingMap[activeConvId] || {});
    return entries
      .filter(([uid]) => Number(uid) !== Number(currentUserId))
      .map(([, name]) => name);
  }, [typingMap, activeConvId, currentUserId]);

  const openTaskCount = useMemo(
    () => tasks.filter((t) => !['DONE', 'REJECTED'].includes(t.status)).length,
    [tasks]
  );

  const proposedTaskCount = useMemo(
    () => tasks.filter((t) => t.status === 'PROPOSED').length,
    [tasks]
  );

  const linkedTrip = useMemo(() => {
    if (!convDetail?.trip_id) return null;
    const found = trips.find((t) => Number(t.trip_id) === Number(convDetail.trip_id));
    if (found) return found;
    const td = tripDetail?.trip || tripDetail;
    return td && Number(td.trip_id) === Number(convDetail.trip_id) ? td : null;
  }, [convDetail, trips, tripDetail]);

  const scheduledLegsCount = useMemo(() => {
    if (!linkedTrip) return 0;
    const activeItin = itineraries.find((i) => Number(i.trip_id) === Number(linkedTrip.trip_id));
    return Array.isArray(activeItin?.legs) ? activeItin.legs.length : 0;
  }, [linkedTrip, itineraries]);

  if (!token) {
    return (
      <div className="bg-white border border-hairline rounded-2xl p-10 text-center space-y-3">
        <div className="w-11 h-11 rounded-full bg-surface-soft border border-hairline mx-auto flex items-center justify-center">
          <Lock className="w-5 h-5 text-black" />
        </div>
        <h3 className="text-base font-bold text-black">Sign in to open Trip Chat</h3>
        <p className="text-xs text-black/60 max-w-sm mx-auto">
          Discuss trip plans, assign group tasks, and sync itinerary changes in real time.
        </p>
        <button
          type="button"
          onClick={onOpenAuth}
          className="px-5 py-2 rounded-pill bg-black text-white text-xs font-semibold hover:bg-black/85"
        >
          Sign In
        </button>
      </div>
    );
  }

  async function handleSendMessage(payload) {
    if (!activeConvId) return;
    const res = await chatApi.sendMessage(activeConvId, payload);
    if (res.agent_error) showNotice(res.agent_error);
    if (Number(activeConvIdRef.current) !== Number(activeConvId)) return;
    if (!isFilteredRef.current) setMessages((prev) => {
      const next = [...prev];
      if (res.message && !next.some((m) => m.message_id === res.message.message_id)) {
        next.push(res.message);
      }
      if (res.agent_message && !next.some((m) => m.message_id === res.agent_message.message_id)) {
        next.push(res.agent_message);
      }
      return next.sort((a, b) => a.message_id - b.message_id);
    });
    if (res.proposed_task) {
      chatApi.listTasks(activeConvId).then((r) => setTasks(r.tasks || [])).catch(() => {});
    }
    if (res.plan_action) {
      chatApi.listPlanActions(activeConvId).then((r) => setPlanActions(r.plan_actions || [])).catch(() => {});
    }
    const resolvedTripId = Number(
      convDetail?.trip_id || res.agent_message?.agent_metadata_json?.trip_id || 0
    );
    if (resolvedTripId) {
      if (!convDetail?.trip_id) {
        chatApi.getConversation(activeConvId).then((d) => setConvDetail(d.conversation)).catch(() => {});
        lastSyncedTripIdRef.current = resolvedTripId;
        setActiveTripId?.(resolvedTripId);
      }
      chatApi.getTripPlanSnapshot(resolvedTripId).then(setPlanSnapshot).catch(() => {});
      onRefresh?.(resolvedTripId);
    }
    chatApi.listConversations().then((r) => setConversations(r.conversations || [])).catch(() => {});
  }

  async function handleRespondPlanAction(actionId, action) {
    if (!activeConvId) return;
    setBusyPlanActionId(actionId);
    try {
      const res = await chatApi.respondPlanAction(actionId, { action });
      await chatApi.listPlanActions(activeConvId).then((r) => setPlanActions(r.plan_actions || []));
      if (convDetail?.trip_id) {
        const snap = await chatApi.getTripPlanSnapshot(convDetail.trip_id);
        setPlanSnapshot(snap);
        onRefresh?.(convDetail.trip_id);
      }
      if (res?.created_leg) {
        onItinerarySynced?.(convDetail?.trip_id, res.created_leg);
      }
      showNotice(action === 'CONFIRM' ? 'Plan updated.' : 'Proposal dismissed.');
    } catch (err) {
      showError(err.message);
    } finally {
      setBusyPlanActionId(null);
    }
  }

  async function handleProposePlan(itineraryId = null) {
    if (!activeConvId) return;
    try {
      const res = await chatApi.proposePlanInChat(activeConvId, itineraryId);
      if (res?.agent_message) {
        setMessages((prev) =>
          prev.some((m) => m.message_id === res.agent_message.message_id) ? prev : [...prev, res.agent_message]
        );
      }
      if (convDetail?.trip_id) {
        setPlanSnapshot(await chatApi.getTripPlanSnapshot(convDetail.trip_id));
        onRefresh?.(convDetail.trip_id);
      }
      showNotice('Sent for group approval.');
    } catch (err) {
      showError(err.message);
    }
  }

  async function handleVotePlan(proposalId, choice) {
    if (!activeConvId) return;
    try {
      const res = await chatApi.votePlanInChat(activeConvId, proposalId, choice);
      if (res?.agent_message) {
        setMessages((prev) =>
          prev.some((m) => m.message_id === res.agent_message.message_id) ? prev : [...prev, res.agent_message]
        );
      }
      if (convDetail?.trip_id) {
        setPlanSnapshot(await chatApi.getTripPlanSnapshot(convDetail.trip_id));
        onRefresh?.(convDetail.trip_id);
      }
      showNotice(`Vote recorded: ${choice}`);
    } catch (err) {
      showError(err.message);
    }
  }

  async function handleFinalizePlan(itineraryId = null) {
    if (!activeConvId) return;
    try {
      const res = await chatApi.finalizePlanInChat(activeConvId, itineraryId);
      if (res?.agent_message) {
        setMessages((prev) =>
          prev.some((m) => m.message_id === res.agent_message.message_id) ? prev : [...prev, res.agent_message]
        );
      }
      if (convDetail?.trip_id) {
        setPlanSnapshot(await chatApi.getTripPlanSnapshot(convDetail.trip_id));
        onRefresh?.(convDetail.trip_id);
      }
      showNotice('The plan is approved. It can now be paid for.');
    } catch (err) {
      showError(err.message);
    }
  }

  function handlePayAndBookPlan(itineraryId = null) {
    if (!convDetail?.trip_id) return;
    const itin = planSnapshot?.active_itinerary;
    const targetItinId = itineraryId || itin?.itinerary_id;
    const totalInr = Number(planSnapshot?.readiness?.total_cost_inr || 0);
    if (!targetItinId || totalInr <= 0) {
      showError('Approved itinerary with positive total is required before payment.');
      return;
    }
    openRazorpayCheckout({
      title: `Book Plan v${itin?.version || 1}`,
      description: itin?.summary || linkedTrip?.title || 'Group Trip Booking',
      customerName: activeUser?.full_name || 'Traveler',
      customerEmail: activeUser?.email || 'traveler@yatra.local',
      tripId: convDetail.trip_id,
      itineraryId: targetItinId,
      conversationId: activeConvId,
      purpose: 'ITINERARY_BOOKING',
      onSuccess: async (paymentDetails) => {
        const result = paymentDetails.backend_result;
        if (result?.saga?.rolled_back) {
          const outcome = result.payment?.status === 'REFUNDED' ? 'Payment refunded.' : 'Refund not confirmed.';
          showError(`The booking did not go through and was undone. ${outcome} ${result.saga.failure_reason || ''}`);
        } else if (result?.saga?.saga?.state === 'CONFIRMED') {
          showNotice(`${inr(paymentDetails.amount_inr)} paid. The whole trip is booked.`);
        } else {
          showError('Payment was received. Booking confirmation is still pending.');
        }
        setPlanSnapshot(await chatApi.getTripPlanSnapshot(convDetail.trip_id).catch(() => null));
        onRefresh?.(convDetail.trip_id);
      },
      onFailure: (err) => {
        showError(err.description || 'Payment failed.');
      },
    });
  }

  async function handleEditMessage(messageId, newBody) {
    try {
      const res = await chatApi.editMessage(messageId, newBody);
      if (res.message) {
        setMessages((prev) => prev.map((m) => (m.message_id === messageId ? res.message : m)));
      }
    } catch (err) {
      showError(err.message);
    }
  }

  async function handleDeleteMessage(messageId) {
    try {
      const res = await chatApi.deleteMessage(messageId);
      if (res.message) {
        setMessages((prev) => prev.map((m) => (m.message_id === messageId ? res.message : m)));
      }
    } catch (err) {
      showError(err.message);
    }
  }

  async function handleTogglePin(messageId, pin) {
    try {
      const res = await chatApi.setPin(messageId, pin);
      if (res.message) {
        setMessages((prev) => prev.map((m) => (m.message_id === messageId ? res.message : m)));
      }
    } catch (err) {
      showError(err.message);
    }
  }

  async function handleToggleBookmark(messageId) {
    try {
      const res = await chatApi.toggleBookmark(messageId);
      setMessages((prev) =>
        prev.map((m) =>
          m.message_id === messageId ? { ...m, is_bookmarked: res.is_bookmarked } : m
        )
      );
    } catch (err) {
      showError(err.message);
    }
  }

  async function handleQuickSummarize() {
    if (!activeConvId || summarizingTop) return;
    setSummarizingTop(true);
    try {
      await chatApi.summarizeConversation(activeConvId);
      showNotice('Summary posted.');
    } catch (err) {
      showError(err.message);
    } finally {
      setSummarizingTop(false);
    }
  }

  function handleSelectConversation(convId) {
    setSearchQuery('');
    setOnlyPinned(false);
    setOnlyBookmarked(false);
    setThreadRootId(null);
    setFocusedTaskId(null);
    setActiveConvId(convId);
    setMobileShowChat(true);
    const chosen = conversations.find((c) => Number(c.conversation_id) === Number(convId));
    if (chosen?.trip_id && trips.some((trip) => Number(trip.trip_id) === Number(chosen.trip_id)) && setActiveTripId && Number(chosen.trip_id) !== Number(tripId)) {
      lastSyncedTripIdRef.current = Number(chosen.trip_id);
      setActiveTripId(Number(chosen.trip_id));
    }
  }

  return (
    <div className="space-y-3">
      {/* Contextual Action Bar aligned to the active conversation */}
      {convDetail && (
        <div className="px-3.5 py-1.5 bg-block-lime border border-hairline rounded-xl flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 min-w-0 text-xs text-black">
            {linkedTrip ? (
              <>
                <span className="font-bold truncate max-w-[260px]">{linkedTrip.title}</span>
                <span>{fmtDateRange(linkedTrip.start_date, linkedTrip.end_date)}</span>
                <span className="text-black/70 font-medium">
                  {scheduledLegsCount} stops · {openTaskCount} open task{openTaskCount === 1 ? '' : 's'}
                </span>
              </>
            ) : (
              <>
                <span className="font-bold truncate">{convDetail.display_title || convDetail.title}</span>
                <span className="text-black/70 font-medium">
                  {members.length} member{members.length === 1 ? '' : 's'} · {openTaskCount} open task
                  {openTaskCount === 1 ? '' : 's'}
                </span>
              </>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5 shrink-0">
            <button
              type="button"
              disabled={summarizingTop}
              onClick={handleQuickSummarize}
              className="px-3 py-1 rounded-pill bg-white hover:bg-surface-soft border border-hairline text-xs font-semibold text-black flex items-center gap-1 disabled:opacity-50"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>{summarizingTop ? 'Summarizing...' : 'Summarize'}</span>
            </button>

            <button
              type="button"
              onClick={() => {
                setDrawerTab('TASKS');
                setNewTaskTrigger((n) => n + 1);
              }}
              className="px-3 py-1 rounded-pill bg-white hover:bg-surface-soft border border-hairline text-xs font-semibold text-black flex items-center gap-1"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>
                {proposedTaskCount > 0 ? `Review Tasks (${proposedTaskCount})` : 'Add Task'}
              </span>
            </button>

            {convDetail.trip_id && onNavigateTab && (
              <button
                type="button"
                onClick={() => onNavigateTab('itinerary', convDetail.trip_id)}
                className="px-3 py-1 rounded-pill bg-black text-white hover:bg-black/85 text-xs font-semibold flex items-center gap-1"
              >
                <Calendar className="w-3.5 h-3.5" />
                <span>Open Plan</span>
              </button>
            )}
          </div>
        </div>
      )}

      {noticeMsg && createPortal(
        <div role="status" className="pointer-events-none fixed inset-x-4 top-5 z-[60] flex justify-center">
          <div className="px-4 py-2 text-sm font-semibold bg-block-lime border border-hairline text-black rounded-xl shadow-lg text-center">
            {noticeMsg}
          </div>
        </div>,
        document.body,
      )}

      {(errorMsg || realtimeStatus === 'reconnecting') && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          {errorMsg && (
            <div className="flex-1 px-3 py-2 text-xs font-medium bg-red-50 border border-red-200 text-red-700 rounded-xl flex items-center justify-between">
              <span>{errorMsg}</span>
              <button
                type="button"
                onClick={() => setErrorMsg('')}
                className="ml-3 font-bold underline"
              >
                Dismiss
              </button>
            </div>
          )}
          {realtimeStatus === 'reconnecting' && (
            <div className="px-3 py-1.5 text-xs bg-surface-soft border border-hairline text-black/70 rounded-xl flex items-center gap-1.5">
              <RefreshCw className="w-3 h-3 animate-spin" />
              <span>Reconnecting live sync...</span>
            </div>
          )}
        </div>
      )}

      <div className="bg-white border border-hairline rounded-2xl overflow-hidden flex h-[calc(100vh-165px)] min-h-[580px]">
        {/* Left: Conversation List */}
        <div className={`${mobileShowChat ? 'hidden' : 'flex'} ${showSidebar ? 'md:flex' : 'md:hidden'} w-full md:w-auto h-full`}>
          <ConversationSidebar
            conversations={conversations}
            activeConversationId={activeConvId}
            onSelectConversation={handleSelectConversation}
            onOpenNewModal={() => setShowNewModal(true)}
            onOpenInvitesModal={() => setShowInvitesModal(true)}
            pendingInviteCount={myInvitations.length}
          />
        </div>

        {/* Center: Main Group Discussion */}
        <div className={`${mobileShowChat ? 'flex' : 'hidden md:flex'} flex-1 min-w-0 h-full`}>
          <ChatWindow
            conversation={Number(convDetail?.conversation_id) === Number(activeConvId) ? convDetail : null}
            tripsCount={trips.length}
            onOpenTrips={() => onNavigateTab?.('trips')}
            onOpenNewGroup={() => setShowNewModal(true)}
            members={members}
            messages={messages}
            hasOlderMessages={hasOlderMessages}
            loadingOlderMessages={loadingOlderMessages}
            onLoadOlderMessages={loadOlderMessages}
            openTaskCount={openTaskCount}
            planSnapshot={planSnapshot}
            planActions={planActions}
            busyPlanActionId={busyPlanActionId}
            currentUserId={currentUserId}
            onlineUserIds={onlineUserIds}
            typingUsers={activeTypingNames}
            myMembership={myMembership}
            searchQuery={searchQuery}
            onlyPinned={onlyPinned}
            onlyBookmarked={onlyBookmarked}
            threadRootId={threadRootId}
            activeDrawerTab={drawerTab}
            onBackMobile={() => setMobileShowChat(false)}
            onSearchChange={setSearchQuery}
            onToggleOnlyPinned={() => setOnlyPinned((v) => !v)}
            onToggleOnlyBookmarked={() => setOnlyBookmarked((v) => !v)}
            onSetThreadRootId={setThreadRootId}
            onOpenDrawerTab={(tab) => setDrawerTab((prev) => (prev === tab ? null : tab))}
            showSidebar={showSidebar}
            onToggleSidebar={() => setShowSidebar((s) => !s)}
            onSendMessage={handleSendMessage}
            onEditMessage={handleEditMessage}
            onDeleteMessage={handleDeleteMessage}
            onTogglePin={handleTogglePin}
            onToggleBookmark={handleToggleBookmark}
            onForwardMessage={(msg) => setForwardMsg(msg)}
            onTypingChange={(isTyping) => {
              if (activeConvId) liveClientRef.current?.sendTyping(activeConvId, isTyping);
            }}
            onFocusTask={(taskId) => {
              setFocusedTaskId(taskId);
              setDrawerTab('TASKS');
            }}
            onRespondPlanAction={handleRespondPlanAction}
            onProposePlan={handleProposePlan}
            onVotePlan={handleVotePlan}
            onFinalizePlan={canFinalizePlan ? handleFinalizePlan : undefined}
            onPayPlan={handlePayAndBookPlan}
          />
        </div>

        {/* Right: Plan, Tasks or Group Panel (opens on demand) */}
        {drawerTab && convDetail && (
          <div className="hidden lg:flex h-full">
            <ContextDrawer
              activeTab={drawerTab}
              newTaskTrigger={newTaskTrigger}
              conversation={convDetail}
              members={members}
              myMembership={myMembership}
              tasks={tasks}
              planSnapshot={planSnapshot}
              planActions={planActions}
              busyPlanActionId={busyPlanActionId}
              groupInvitations={groupInvitations}
              platformUsers={platformUsers}
              onlineUserIds={onlineUserIds}
              focusedTaskId={focusedTaskId}
              onClose={() => setDrawerTab(null)}
              onTabChange={setDrawerTab}
              onJumpToMessage={(msgId) => {
                const el = document.getElementById(`msg-${msgId}`);
                if (el) {
                  el.scrollIntoView({ behavior: 'smooth', block: 'center' });
                  el.classList.add('ring-2', 'ring-black');
                  setTimeout(() => el.classList.remove('ring-2', 'ring-black'), 1400);
                }
              }}
              onRefreshConversation={() => {
                loadConversationData(activeConvId);
                loadBootstrap(activeConvId);
              }}
              onRefreshTasks={() =>
                chatApi.listTasks(activeConvId).then((r) => setTasks(r.tasks || []))
              }
              onRefreshInvitations={() =>
                chatApi
                  .listGroupInvitations(activeConvId)
                  .then((r) => setGroupInvitations(r.invitations || []))
              }
              onSendCopilotPrompt={(text) => handleSendMessage({ body: text, mentions: [], attachments: [] })}
              onRespondPlanAction={handleRespondPlanAction}
              onProposePlan={handleProposePlan}
              onVotePlan={handleVotePlan}
              onFinalizePlan={canFinalizePlan ? handleFinalizePlan : undefined}
              onPayPlan={handlePayAndBookPlan}
              onError={showError}
              onSuccessNotice={showNotice}
              onItinerarySynced={(tid, leg) => {
                onItinerarySynced?.(tid, leg);
                onRefresh?.(tid);
              }}
            />
          </div>
        )}
      </div>

      {/* Tablet / Mobile Slide-Over Drawer */}
      {drawerTab && convDetail && (
        <div className="lg:hidden fixed inset-0 z-40 flex justify-end bg-black/40">
          <div className="w-full max-w-sm h-full bg-white shadow-2xl">
            <ContextDrawer
              activeTab={drawerTab}
              newTaskTrigger={newTaskTrigger}
              conversation={convDetail}
              members={members}
              myMembership={myMembership}
              tasks={tasks}
              planSnapshot={planSnapshot}
              planActions={planActions}
              busyPlanActionId={busyPlanActionId}
              groupInvitations={groupInvitations}
              platformUsers={platformUsers}
              onlineUserIds={onlineUserIds}
              focusedTaskId={focusedTaskId}
              onClose={() => setDrawerTab(null)}
              onTabChange={setDrawerTab}
              onJumpToMessage={(msgId) => {
                setDrawerTab(null);
                setTimeout(() => {
                  const el = document.getElementById(`msg-${msgId}`);
                  if (el) {
                    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
                    el.classList.add('ring-2', 'ring-black');
                    setTimeout(() => el.classList.remove('ring-2', 'ring-black'), 1400);
                  }
                }, 80);
              }}
              onRefreshConversation={() => {
                loadConversationData(activeConvId);
                loadBootstrap(activeConvId);
              }}
              onRefreshTasks={() =>
                chatApi.listTasks(activeConvId).then((r) => setTasks(r.tasks || []))
              }
              onRefreshInvitations={() =>
                chatApi
                  .listGroupInvitations(activeConvId)
                  .then((r) => setGroupInvitations(r.invitations || []))
              }
              onSendCopilotPrompt={(text) => handleSendMessage({ body: text, mentions: [], attachments: [] })}
              onRespondPlanAction={handleRespondPlanAction}
              onProposePlan={handleProposePlan}
              onVotePlan={handleVotePlan}
              onFinalizePlan={canFinalizePlan ? handleFinalizePlan : undefined}
              onPayPlan={handlePayAndBookPlan}
              onError={showError}
              onSuccessNotice={showNotice}
              onItinerarySynced={(tid, leg) => {
                onItinerarySynced?.(tid, leg);
                onRefresh?.(tid);
              }}
            />
          </div>
        </div>
      )}

      {/* Modals */}
      <NewConversationModal
        open={showNewModal}
        initialInviteCode={inviteCode}
        onClose={() => {
          setShowNewModal(false);
          if (!inviteCode) return;
          setInviteCode('');
          const url = new URL(window.location.href);
          url.searchParams.delete('invite');
          window.history.replaceState(null, '', url);
        }}
        currentUserId={currentUserId}
        platformUsers={platformUsers}
        trips={trips}
        onCreated={(conv) => {
          loadBootstrap(conv?.conversation_id);
          setMobileShowChat(true);
        }}
      />

      <InvitationsModal
        open={showInvitesModal}
        onClose={() => setShowInvitesModal(false)}
        invitations={myInvitations}
        onUpdated={(joinedConvId) => {
          loadBootstrap(joinedConvId || activeConvId);
          if (joinedConvId) setMobileShowChat(true);
        }}
      />

      <ForwardMessageModal
        open={Boolean(forwardMsg)}
        message={forwardMsg}
        conversations={conversations}
        onClose={() => setForwardMsg(null)}
        onForwarded={(targetConvId) => {
          showNotice('Message forwarded.');
          if (targetConvId !== activeConvId) {
            setActiveConvId(targetConvId);
          }
        }}
      />
    </div>
  );
}
