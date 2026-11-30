<template>
  <div class="dashboard">
    <div class="dashboard-header-container">
      <h1 class="page-title">Painel</h1>
      <div class="dashboard-header-actions">
        <div class="stream-status" :class="`stream-${feedStreamStatus}`" role="status" aria-live="polite">
          <span class="stream-status-dot" aria-hidden="true"></span>
          <span>{{ feedStreamStatusLabel }}</span>
        </div>
        <div class="dashboard-tabs" role="group" aria-label="Seção do painel">
          <button
            :class="['tab-btn', { active: activeTab === 'feed' }]"
            :aria-pressed="activeTab === 'feed'"
            @click="activeTab = 'feed'"
          >
            Feed
          </button>
          <button
            :class="['tab-btn', { active: activeTab === 'watchlist' }]"
            :aria-pressed="activeTab === 'watchlist'"
            @click="activeTab = 'watchlist'"
          >
            Watchlist
          </button>
        </div>
      </div>
    </div>
    
    <div class="dashboard-grid">
      <!-- Left Column: Feed de Alertas -->
      <div :class="['col-feed', { 'active-tab': activeTab === 'feed' }]">
        <div class="metrics">
          <div class="metric-card">
            <span class="metric-value data-mono">{{ analyzedMessages ?? '—' }}</span>
            <span class="metric-label label-caps">Mensagens Analisadas</span>
          </div>
          <div class="metric-card">
            <span class="metric-value highlight data-mono">{{ feedLoading || feedError ? '—' : alerts.length }}</span>
            <span class="metric-label label-caps">Hits nesta página</span>
          </div>
          <div class="metric-card">
            <span class="metric-value data-mono">{{ monitoredGroups ?? '—' }}</span>
            <span class="metric-label label-caps">Grupos Configurados</span>
          </div>
        </div>

        <div class="feed-filters">
          <div class="feed-filter-grid">
            <label class="feed-filter-field">
              <span class="label-caps">Texto</span>
              <input
                v-model="searchQuery"
                type="search"
                class="form-input"
                maxlength="200"
                placeholder="Mensagem, alvo ou grupo"
              />
            </label>
            <label class="feed-filter-field">
              <span class="label-caps">Tipo</span>
              <select v-model="selectedType" class="form-input">
                <option value="all">Todos os tipos</option>
                <option value="email">E-mail</option>
                <option value="domain">Domínio</option>
                <option value="cpf">CPF</option>
              </select>
            </label>
            <label class="feed-filter-field">
              <span class="label-caps">Alvo</span>
              <input
                v-model="targetQuery"
                type="search"
                class="form-input"
                maxlength="320"
                placeholder="Filtrar pelo alvo"
              />
            </label>
            <label class="feed-filter-field">
              <span class="label-caps">Grupo ou ID</span>
              <input
                v-model="groupQuery"
                type="search"
                class="form-input"
                maxlength="255"
                placeholder="Nome do grupo ou ID do chat"
              />
            </label>
            <label class="feed-filter-field">
              <span class="label-caps">De</span>
              <input
                v-model="startDate"
                type="date"
                class="form-input"
                :max="endDate || undefined"
              />
            </label>
            <label class="feed-filter-field">
              <span class="label-caps">Até</span>
              <input
                v-model="endDate"
                type="date"
                class="form-input"
                :min="startDate || undefined"
              />
            </label>
          </div>
          <div class="feed-filter-summary">
            <span class="data-mono">
              Página {{ currentPage + 1 }} ·
              <template v-if="feedLoading">carregando resultados</template>
              <template v-else-if="feedError">resultados indisponíveis</template>
              <template v-else>{{ alerts.length }} {{ alerts.length === 1 ? 'alerta' : 'alertas' }} nesta página</template>.
              O total global não é informado.
            </span>
            <button
              type="button"
              class="btn btn-secondary"
              :disabled="!hasFeedFilters"
              @click="clearFeedFilters"
            >
              Limpar filtros
            </button>
          </div>
        </div>

        <div class="card feed-container">
          <div v-if="feedLoading" class="feed-message data-mono" role="status" aria-live="polite">
            Carregando alertas…
          </div>
          <div v-else-if="feedError" class="feed-message feed-error" role="alert">
            <p>{{ feedError }}</p>
            <button type="button" class="btn btn-secondary" @click="retryFeed">Tentar novamente</button>
          </div>
          <div v-else class="feed">
            <div class="alert-item" v-for="alert in alerts" :key="alert.id">
              <div class="alert-header">
                <div class="alert-meta">
                  <span :class="['tag', `tag-${alert.target_type}`]">{{ alert.target_value }}</span>
                  <span class="time data-mono">{{ alert.timestamp }}</span>
                </div>
                <div class="group-info label-caps">
                  // {{ alert.telegram_group_name }}
                </div>
              </div>
              <div class="alert-body">
                <p class="message-text">
                  <template
                    v-for="(part, partIndex) in highlightTarget(alert.message_text, alert.target_value)"
                    :key="partIndex"
                  >
                    <mark v-if="part.match">{{ part.text }}</mark>
                    <template v-else>{{ part.text }}</template>
                  </template>
                </p>
              </div>
              <div class="alert-footer">
                <button type="button" class="btn btn-secondary" @click="openContextModal(alert, $event)">Contexto Completo</button>
              </div>
            </div>

            <div v-if="alerts.length === 0 && hasFeedFilters" class="empty-state">
              <span class="icon">🔍</span>
              <h3>NENHUM RESULTADO</h3>
              <p class="data-mono">NENHUM ALERTA CORRESPONDE AOS FILTROS NESTA PÁGINA.</p>
            </div>
            <div v-else-if="alerts.length === 0" class="empty-state">
              <span class="icon">📡</span>
              <h3>{{ currentPage > 0 ? 'FIM DOS RESULTADOS' : 'RADAR LIMPO' }}</h3>
              <p class="data-mono">
                {{ currentPage > 0 ? 'NÃO HÁ ALERTAS NESTA PÁGINA.' : 'NENHUM ALERTA ENCONTRADO.' }}
              </p>
            </div>
          </div>
          <div class="feed-pagination" aria-label="Paginação do feed">
            <button
              type="button"
              class="btn btn-secondary"
              :disabled="feedLoading || currentPage === 0"
              @click="previousFeedPage"
            >
              ← Anterior
            </button>
            <span class="data-mono">
              Página {{ currentPage + 1 }}
              <template v-if="feedLoading">· carregando</template>
              <template v-else-if="feedError">· não carregada</template>
              <template v-else-if="hasNextPage">· há mais resultados</template>
              <template v-else>· fim dos resultados</template>
            </span>
            <button
              type="button"
              class="btn btn-secondary"
              :disabled="feedLoading || !hasNextPage"
              @click="nextFeedPage"
            >
              Próxima →
            </button>
          </div>
        </div>
      </div>

      <!-- Right Column: Watchlist & Groups -->
      <div :class="['col-watchlist', { 'active-tab': activeTab === 'watchlist' }]">
        <div class="watchlist-section">
          <div class="header-actions">
            <div class="section-title-tabs" role="group" aria-label="Conteúdo monitorado">
              <button 
                type="button"
                :class="['section-tab-btn', 'label-caps', { active: watchlistSubTab === 'targets' }]" 
                :aria-pressed="watchlistSubTab === 'targets'"
                @click="switchWatchlistSubTab('targets')"
              >
                Alvos Monitorados
              </button>
              <button 
                type="button"
                :class="['section-tab-btn', 'label-caps', { active: watchlistSubTab === 'groups' }]" 
                :aria-pressed="watchlistSubTab === 'groups'"
                @click="switchWatchlistSubTab('groups')"
              >
                Grupos Monitorados
              </button>
            </div>
            <div class="header-buttons">
              <template v-if="watchlistSubTab === 'targets'">
                <button
                  type="button"
                  class="btn btn-secondary"
                  title="Arquivo .txt com um alvo por linha; o tipo é detectado automaticamente"
                  @click="triggerTargetImport"
                >
                  [↑] Importar
                </button>
                <button
                  type="button"
                  class="btn btn-primary"
                  ref="addTargetTriggerEl"
                  @click="openAddTargetModal"
                >
                  [+] Adicionar Alvo
                </button>
              </template>
              <template v-else>
                <button
                  type="button"
                  class="btn btn-secondary"
                  title="Arquivo .txt com um grupo/canal por linha"
                  @click="triggerGroupImport"
                >
                  [↑] Importar
                </button>
                <button
                  type="button"
                  class="btn btn-primary"
                  ref="addGroupTriggerEl"
                  @click="openAddGroupModal"
                >
                  [+] Adicionar Grupo
                </button>
              </template>
            </div>
          </div>

          <div v-if="importFeedback" :class="['import-feedback', importFeedback.type]">
            <span>{{ importFeedback.message }}</span>
            <button type="button" class="btn-close" aria-label="Fechar mensagem de importação" @click="clearImportFeedback">×</button>
          </div>
          <div v-if="actionFeedback && !showAddModal && !showAddGroupModal" class="action-feedback" role="alert">
            <span>{{ actionFeedback }}</span>
            <button type="button" class="btn-close" aria-label="Fechar mensagem" @click="actionFeedback = ''">×</button>
          </div>

          <input ref="targetFileInput" type="file" accept=".txt,.csv" class="hidden-file-input" @change="handleTargetFile" />
          <input ref="groupFileInput" type="file" accept=".txt,.csv" class="hidden-file-input" @change="handleGroupFile" />

          <!-- Watchlist (Targets) Tab Content -->
          <div v-if="watchlistSubTab === 'targets'" class="card table-container">
            <div v-if="watchlistLoading && !watchlistLoaded" class="list-message data-mono" role="status" aria-live="polite">
              Carregando alvos monitorados…
            </div>
            <div v-else-if="watchlistError && !watchlistLoaded" class="list-message list-error" role="alert">
              <span>{{ watchlistError }}</span>
              <button type="button" class="btn btn-secondary" @click="loadWatchlist">Tentar novamente</button>
            </div>
            <div v-else-if="watchlistError" class="list-stale-warning data-mono" role="status">
              {{ watchlistError }} Exibindo os últimos dados carregados.
              <button type="button" class="btn btn-secondary" @click="loadWatchlist">Tentar novamente</button>
            </div>
            <table v-if="watchlistLoaded || (!watchlistLoading && !watchlistError)" class="target-table">
              <thead>
                <tr class="label-caps">
                  <th>Alvo</th>
                  <th>Tipo</th>
                  <th>Inserção</th>
                  <th>Status</th>
                  <th>Ações</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="target in visibleTargets" :key="target.id">
                  <td class="data-mono">{{ target.value }}</td>
                  <td>
                    <span :class="['tag', `tag-${target.type}`]">{{ target.type }}</span>
                  </td>
                  <td class="data-mono text-muted">{{ target.added_at }}</td>
                  <td>
                    <span class="status-indicator">
                      <span class="dot" :style="{ backgroundColor: target.is_active ? 'var(--success)' : 'var(--text-muted)' }"></span>
                      <span class="label-caps">{{ target.is_active ? 'Ativo' : 'Inativo' }}</span>
                    </span>
                  </td>
                  <td class="actions">
                    <button
                      type="button"
                      class="btn-icon text-danger data-mono"
                      :aria-label="`Remover alvo ${target.value}`"
                      @click="removeTarget(target)"
                    >
                      Remover
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
            <nav v-if="targetPageCount > 1" class="list-pagination" aria-label="Paginação da watchlist">
              <button type="button" class="btn btn-secondary" :disabled="targetPage === 0" @click="targetPage--">
                Anterior
              </button>
              <span class="data-mono">Página {{ targetPage + 1 }} de {{ targetPageCount }}</span>
              <button type="button" class="btn btn-secondary" :disabled="targetPage >= targetPageCount - 1" @click="targetPage++">
                Próxima
              </button>
            </nav>

            <div v-if="watchlistLoaded && !watchlistError && targets.length === 0" class="empty-state">
              <span class="icon">📋</span>
              <h3 class="label-caps">WATCHLIST VAZIA</h3>
              <p class="data-mono">INSIRA ALVOS PARA INICIAR A TELEMETRIA.</p>
            </div>
          </div>

          <!-- Monitored Groups Tab Content -->
          <div v-else-if="watchlistSubTab === 'groups'" class="card table-container">
            <div v-if="groupsLoading && !groupsLoaded" class="list-message data-mono" role="status" aria-live="polite">
              Carregando grupos monitorados…
            </div>
            <div v-else-if="groupsError && !groupsLoaded" class="list-message list-error" role="alert">
              <span>{{ groupsError }}</span>
              <button type="button" class="btn btn-secondary" @click="loadGroups">Tentar novamente</button>
            </div>
            <div v-else-if="groupsError" class="list-stale-warning data-mono" role="status">
              {{ groupsError }} Exibindo os últimos dados carregados.
              <button type="button" class="btn btn-secondary" @click="loadGroups">Tentar novamente</button>
            </div>
            <div class="source-health-summary">
              <p class="source-health-explainer data-mono">
                “Pronta” significa identificada, acessível e preparada para monitoramento; não indica atividade recente.
                “Sem confirmação” pode significar ausência de relatório ou worker sem heartbeat recente — não é, por si só, uma falha.
              </p>
              <p v-if="sourceHealthLoading && !sourceHealthLoaded" class="source-health-refreshing data-mono" role="status" aria-live="polite">
                Carregando saúde das fontes…
              </p>
              <p v-if="sourceHealthRefreshing && sourceHealthLoaded" class="source-health-refreshing data-mono" role="status" aria-live="polite">
                Atualizando saúde das fontes…
              </p>
              <div v-if="sourceHealthError" class="source-health-error" role="alert">
                <span>{{ sourceHealthError }}</span>
                <button type="button" class="btn btn-secondary" @click="loadGroupsStatus">
                  Tentar novamente
                </button>
              </div>
            </div>
            <table v-if="groupsLoaded || (!groupsLoading && !groupsError)" class="target-table">
              <thead>
                <tr class="label-caps">
                  <th>Grupo/Canal</th>
                  <th>Telegram Chat ID</th>
                  <th>Saúde da fonte</th>
                  <th>Ações</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="group in visibleGroups" :key="group.id">
                  <td class="data-mono">{{ group.name }}</td>
                  <td class="data-mono text-muted">{{ group.telegram_chat_id || '-' }}</td>
                  <td>
                    <span
                      v-if="sourceHealthLoading && !sourceHealthLoaded"
                      class="source-health-badge source-health-pending"
                    >
                      <span class="dot" aria-hidden="true"></span>
                      Carregando…
                    </span>
                    <span
                      v-else-if="sourceHealthError"
                      class="source-health-badge source-health-error-badge"
                      :title="sourceHealthError"
                    >
                      <span class="dot" aria-hidden="true"></span>
                      Indisponível
                    </span>
                    <span
                      v-else
                      :class="['source-health-badge', `source-health-${sourceHealthInfo(group.id).status}`]"
                      :title="sourceHealthInfo(group.id).description"
                    >
                      <span class="dot" aria-hidden="true"></span>
                      {{ sourceHealthInfo(group.id).label }}
                    </span>
                  </td>
                  <td class="actions">
                    <button
                      type="button"
                      class="btn-icon text-danger data-mono"
                      :aria-label="`Remover grupo ${group.name}`"
                      @click="removeGroup(group)"
                    >
                      Remover
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
            <nav v-if="groupPageCount > 1" class="list-pagination" aria-label="Paginação dos grupos">
              <button type="button" class="btn btn-secondary" :disabled="groupPage === 0" @click="groupPage--">
                Anterior
              </button>
              <span class="data-mono">Página {{ groupPage + 1 }} de {{ groupPageCount }}</span>
              <button type="button" class="btn btn-secondary" :disabled="groupPage >= groupPageCount - 1" @click="groupPage++">
                Próxima
              </button>
            </nav>

            <div v-if="groupsLoaded && !groupsError && groups.length === 0" class="empty-state">
              <span class="icon">💬</span>
              <h3 class="label-caps">SEM GRUPOS ATIVOS</h3>
              <p class="data-mono">INSIRA GRUPOS PARA INICIAR O MONITORAMENTO.</p>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Add Target Modal -->
    <div v-if="showAddModal" class="modal-overlay" @click.self="closeAddTargetModal">
      <div class="modal-content" role="dialog" aria-modal="true" aria-labelledby="add-target-title" @keydown="trapModalFocus">
        <h3 id="add-target-title" class="modal-title label-caps">Novo Alvo</h3>
        <form @submit.prevent="addTarget">
          <p v-if="actionFeedback" class="modal-action-error" role="alert">{{ actionFeedback }}</p>
          <div class="form-group">
            <label class="form-label" for="new-target-type">Tipo</label>
            <select id="new-target-type" v-model="newTarget.type" class="form-input">
              <option value="email">E-mail</option>
              <option value="domain">Domínio</option>
              <option value="cpf">CPF</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label" for="new-target-value">Valor do alvo</label>
            <input 
              id="new-target-value"
              ref="newTargetValueEl"
              type="text" 
              v-model="newTarget.value" 
              class="form-input" 
              :placeholder="getPlaceholder()"
              required
            />
          </div>
          <div class="form-actions">
            <button type="submit" class="btn btn-primary">Salvar</button>
            <button type="button" class="btn btn-secondary" @click="closeAddTargetModal">Cancelar</button>
          </div>
        </form>
      </div>
    </div>

    <!-- Add Group Modal -->
    <div v-if="showAddGroupModal" class="modal-overlay" @click.self="closeAddGroupModal">
      <div class="modal-content" role="dialog" aria-modal="true" aria-labelledby="add-group-title" @keydown="trapModalFocus">
        <h3 id="add-group-title" class="modal-title label-caps">Novo Grupo</h3>
        <form @submit.prevent="addGroup">
          <p v-if="actionFeedback" class="modal-action-error" role="alert">{{ actionFeedback }}</p>
          <div class="form-group">
            <label class="form-label" for="new-group-name">Nome do canal/grupo (nome ou @username)</label>
            <input 
              id="new-group-name"
              ref="newGroupNameEl"
              type="text" 
              v-model="newGroupName" 
              class="form-input" 
              placeholder="@nomedogrupo"
              required
            />
          </div>
          <div class="form-group">
            <label class="form-label" for="new-group-chat-id">Telegram Chat ID (opcional)</label>
            <input
              id="new-group-chat-id"
              v-model="newGroupChatId"
              type="text"
              class="form-input"
              placeholder="-1001234567890"
              maxlength="64"
              :aria-describedby="groupChatIdError
                ? 'new-group-chat-id-help new-group-chat-id-error'
                : 'new-group-chat-id-help'"
              :aria-invalid="Boolean(groupChatIdError)"
              @input="groupChatIdError = ''"
            />
            <p id="new-group-chat-id-help" class="group-chat-id-help">
              Informe o ID numérico do chat, incluindo o sinal de menos quando houver (ex.: -1001234567890).
              Quando informado, o ID é usado como identificador autoritativo; não haverá fallback pelo nome.
            </p>
            <p v-if="groupChatIdError" id="new-group-chat-id-error" class="group-chat-id-error" role="alert">
              {{ groupChatIdError }}
            </p>
          </div>
          <div class="form-actions">
            <button type="submit" class="btn btn-primary">Salvar</button>
            <button type="button" class="btn btn-secondary" @click="closeAddGroupModal">Cancelar</button>
          </div>
        </form>
      </div>
    </div>

    <!-- Full Context Modal -->
    <div v-if="showContextModal && selectedAlert" class="modal-overlay" @click.self="closeContextModal">
      <div class="modal-content context-modal" role="dialog" aria-modal="true" aria-labelledby="context-modal-title" @keydown="trapModalFocus">
        <div class="modal-header">
          <h3 id="context-modal-title" class="modal-title label-caps">Detalhes do Alerta</h3>
          <button ref="contextCloseButtonEl" type="button" class="btn-close" aria-label="Fechar detalhes do alerta" @click="closeContextModal">×</button>
        </div>
        
        <div class="modal-meta-grid">
          <div class="meta-item">
            <span class="meta-label label-caps">Grupo Telegram</span>
            <span class="meta-value data-mono">{{ selectedAlert.telegram_group_name }}</span>
          </div>
          <div class="meta-item">
            <span class="meta-label label-caps">Alvo Detectado</span>
            <div>
              <span :class="['tag', `tag-${selectedAlert.target_type}`]">{{ selectedAlert.target_value }}</span>
            </div>
          </div>
          <div class="meta-item">
            <span class="meta-label label-caps">Data/Hora Interceptação</span>
            <span class="meta-value data-mono">{{ selectedAlert.timestamp }}</span>
          </div>
        </div>

        <div class="modal-body-content">
          <span class="meta-label label-caps">Mensagem Interceptada</span>
          <div class="message-content-wrapper">
            <pre class="message-pre"><code><template v-for="(part, partIndex) in highlightTarget(selectedAlert.message_text, selectedAlert.target_value)" :key="partIndex"><mark v-if="part.match">{{ part.text }}</mark><template v-else>{{ part.text }}</template></template></code></pre>
          </div>
        </div>

        <section class="replied-message" aria-labelledby="replied-message-title">
          <div class="replied-message-header">
            <span id="replied-message-title" class="meta-label label-caps">Mensagem respondida</span>
            <button
              type="button"
              class="btn btn-secondary"
              :disabled="replyContext.status === 'loading'"
              @click="fetchRepliedMessage"
            >
              {{ replyContext.status === 'found' ? 'Buscar novamente' : 'Buscar mensagem respondida' }}
            </button>
          </div>

          <p v-if="replyContext.status === 'idle'" class="reply-context-feedback data-mono">
            Busca sob demanda. A mensagem relacionada não é persistida.
          </p>
          <p v-else-if="replyContext.status === 'loading'" class="reply-context-feedback data-mono" role="status" aria-live="polite">
            Buscando mensagem respondida…
          </p>
          <div v-else-if="replyContext.status === 'found'" class="reply-context-result">
            <div v-if="replyContext.date || replyContext.message_id != null" class="reply-context-meta data-mono">
              <span v-if="replyContext.date">{{ replyContext.date }}</span>
              <span v-if="replyContext.message_id != null">Mensagem {{ replyContext.message_id }}</span>
            </div>
            <div class="message-content-wrapper reply-message-wrapper">
              <pre class="message-pre"><code>{{ replyContext.message_text }}</code></pre>
            </div>
            <a
              v-if="safeReplyContextLink"
              class="reply-context-link data-mono"
              :href="safeReplyContextLink"
              target="_blank"
              rel="noopener noreferrer"
            >
              Abrir mensagem no Telegram
            </a>
          </div>
          <p v-else-if="replyContext.status === 'not_a_reply'" class="reply-context-feedback data-mono">
            Este alerta não é uma resposta a outra mensagem.
          </p>
          <p v-else-if="replyContext.status === 'worker_offline'" class="reply-context-feedback reply-context-error data-mono" role="status">
            O worker está offline. Não foi possível buscar a mensagem respondida.
          </p>
          <p v-else-if="replyContext.status === 'unavailable'" class="reply-context-feedback reply-context-error data-mono" role="status">
            A mensagem respondida está indisponível ou não pôde ser recuperada.
          </p>
          <p v-else class="reply-context-feedback reply-context-error data-mono" role="alert">
            Não foi possível buscar a mensagem respondida. Tente novamente.
          </p>
        </section>

        <div class="form-actions">
          <button type="button" class="btn btn-secondary" @click="copyAlertText">
            {{ copySuccess ? 'Copiado!' : 'Copiar Mensagem' }}
          </button>
          <button type="button" class="btn btn-primary" @click="closeContextModal">Fechar</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, onUnmounted, computed, watch, nextTick } from 'vue'

const config = useRuntimeConfig()

// Tab state for mobile
const activeTab = ref('feed')

// Feed de Alertas state
const alerts = ref([])
const analyzedMessages = ref(null)
const monitoredGroups = ref(null)
const feedStreamStatus = ref('connecting')
const feedStreamStatusLabel = computed(() => ({
  connecting: 'Conectando ao feed ao vivo…',
  connected: 'Feed ao vivo conectado',
  reconnecting: 'Reconectando ao feed ao vivo…',
  disconnected: 'Feed ao vivo desconectado'
}[feedStreamStatus.value] || 'Status do feed ao vivo indisponível'))
let eventSource = null

// Feed Filters state
const searchQuery = ref('')
const selectedType = ref('all')
const targetQuery = ref('')
const groupQuery = ref('')
const startDate = ref('')
const endDate = ref('')
const currentPage = ref(0)
const hasNextPage = ref(false)
const feedLoading = ref(true)
const feedError = ref('')
const pageSize = 50
let feedRequestVersion = 0
let feedLoadTimer = null
let feedRefreshAfterOpen = false
let feedPageResetPending = false

// Context Modal state
const showContextModal = ref(false)
const selectedAlert = ref(null)
const copySuccess = ref(false)
const contextCloseButtonEl = ref(null)
const contextTriggerEl = ref(null)
const replyContext = ref({ status: 'idle' })
const safeReplyContextLink = computed(() => {
  if (typeof replyContext.value.link !== 'string') return ''
  try {
    const url = new URL(replyContext.value.link)
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : ''
  } catch {
    return ''
  }
})
let replyContextRequestVersion = 0

const hasFeedFilters = computed(() => Boolean(
  searchQuery.value.trim() ||
  selectedType.value !== 'all' ||
  targetQuery.value.trim() ||
  groupQuery.value.trim() ||
  startDate.value ||
  endDate.value
))

const invalidDateRange = computed(() => Boolean(
  startDate.value && endDate.value && startDate.value > endDate.value
))

const dateBoundaryToIso = (dateValue, endOfDay = false) => {
  const [year, month, day] = dateValue.split('-').map(Number)
  const date = endOfDay
    ? new Date(year, month - 1, day, 23, 59, 59, 999)
    : new Date(year, month - 1, day, 0, 0, 0, 0)
  return date.toISOString()
}

const buildFeedQuery = () => {
  const query = {
    limit: pageSize + 1,
    skip: currentPage.value * pageSize
  }
  const q = searchQuery.value.trim()
  const target = targetQuery.value.trim()
  const group = groupQuery.value.trim()

  if (q) query.q = q
  if (selectedType.value !== 'all') query.target_type = selectedType.value
  if (target) query.target = target
  if (group) query.group = group
  if (startDate.value) query.start = dateBoundaryToIso(startDate.value)
  if (endDate.value) query.end = dateBoundaryToIso(endDate.value, true)

  return query
}

const loadFeedHistory = async (requestVersion, preserveResults = false) => {
  if (requestVersion !== feedRequestVersion) return

  feedLoading.value = true
  feedError.value = ''
  if (!preserveResults) {
    alerts.value = []
    hasNextPage.value = false
  }

  try {
    const history = await $fetch(`${config.public.apiBase}/feed/history`, {
      query: buildFeedQuery()
    })
    if (requestVersion !== feedRequestVersion) return

    const results = Array.isArray(history) ? history : []
    hasNextPage.value = results.length > pageSize
    alerts.value = results.slice(0, pageSize)
  } catch (error) {
    if (requestVersion !== feedRequestVersion) return
    console.error('Error loading feed history:', error)
    feedError.value = 'Não foi possível carregar os alertas. Verifique a conexão e tente novamente.'
    alerts.value = []
    hasNextPage.value = false
  } finally {
    if (requestVersion === feedRequestVersion) {
      feedLoading.value = false
      if (feedRefreshAfterOpen) {
        feedRefreshAfterOpen = false
        scheduleFeedLoad({ delay: 0, preserveResults: true })
      }
    }
  }
}

const scheduleFeedLoad = ({ delay = 350, preserveResults = false } = {}) => {
  if (feedLoadTimer) {
    clearTimeout(feedLoadTimer)
    feedLoadTimer = null
  }

  const requestVersion = ++feedRequestVersion
  feedError.value = ''
  if (!preserveResults) {
    alerts.value = []
    hasNextPage.value = false
  }

  if (invalidDateRange.value) {
    feedLoading.value = false
    feedError.value = 'A data inicial deve ser anterior ou igual à data final.'
    return
  }

  feedLoading.value = true
  feedLoadTimer = setTimeout(() => {
    feedLoadTimer = null
    loadFeedHistory(requestVersion, preserveResults)
  }, delay)
}

watch(
  () => [
    searchQuery.value,
    selectedType.value,
    targetQuery.value,
    groupQuery.value,
    startDate.value,
    endDate.value,
    currentPage.value
  ],
  (values, previousValues) => {
    const filtersChanged = values.slice(0, 6).some((value, index) => value !== previousValues[index])
    if (filtersChanged && currentPage.value !== 0) {
      feedPageResetPending = true
      currentPage.value = 0
      scheduleFeedLoad({ delay: 350 })
      return
    }
    if (feedPageResetPending && currentPage.value === 0) {
      feedPageResetPending = false
      return
    }
    scheduleFeedLoad({ delay: filtersChanged ? 350 : 0 })
  }
)

const clearFeedFilters = () => {
  searchQuery.value = ''
  selectedType.value = 'all'
  targetQuery.value = ''
  groupQuery.value = ''
  startDate.value = ''
  endDate.value = ''
}

const previousFeedPage = () => {
  if (currentPage.value > 0) currentPage.value -= 1
}

const nextFeedPage = () => {
  if (hasNextPage.value) currentPage.value += 1
}

const retryFeed = () => scheduleFeedLoad({ delay: 0 })

const handleFeedEvent = (event) => {
  try {
    const data = JSON.parse(event.data)

    if (data.analyzed_messages !== undefined) {
      analyzedMessages.value = data.analyzed_messages
    } else {
      // Refresh from the server instead of inserting SSE data: server-side
      // filters and the current page remain authoritative, without duplicates.
      scheduleFeedLoad({ delay: 250, preserveResults: true })
    }
  } catch (error) {
    console.error('Error parsing feed event:', error)
  }
}

const openContextModal = async (alert, event) => {
  replyContextRequestVersion += 1
  selectedAlert.value = alert
  showContextModal.value = true
  contextTriggerEl.value = event?.currentTarget || null
  copySuccess.value = false
  replyContext.value = { status: 'idle' }
  await nextTick()
  contextCloseButtonEl.value?.focus()
}

const closeContextModal = () => {
  replyContextRequestVersion += 1
  showContextModal.value = false
  selectedAlert.value = null
  copySuccess.value = false
  replyContext.value = { status: 'idle' }
  nextTick(() => contextTriggerEl.value?.focus())
}

const fetchRepliedMessage = async () => {
  if (!selectedAlert.value || replyContext.value.status === 'loading') return

  const alertId = selectedAlert.value.id
  const requestVersion = ++replyContextRequestVersion
  const isCurrentRequest = () => (
    requestVersion === replyContextRequestVersion &&
    showContextModal.value &&
    selectedAlert.value?.id === alertId
  )

  if (alertId == null) {
    replyContext.value = { status: 'error' }
    return
  }

  replyContext.value = { status: 'loading' }
  try {
    const result = await $fetch(
      `${config.public.apiBase}/feed/${encodeURIComponent(String(alertId))}/context`,
      { method: 'POST' }
    )
    if (!isCurrentRequest()) return

    if (result?.status === 'found') {
      replyContext.value = {
        status: 'found',
        message_text: result.message_text == null ? '' : String(result.message_text),
        message_id: result.message_id,
        date: result.date == null ? '' : String(result.date),
        link: result.link
      }
    } else if (result?.status === 'not_a_reply' || result?.status === 'worker_offline' || result?.status === 'unavailable') {
      replyContext.value = { status: result.status }
    } else {
      replyContext.value = { status: 'unavailable' }
    }
  } catch (error) {
    if (!isCurrentRequest()) return
    const status = error?.data?.status
    replyContext.value = {
      status: status === 'worker_offline' || status === 'unavailable' || status === 'not_a_reply'
        ? status
        : 'error'
    }
  }
}

const copyAlertText = async () => {
  if (!selectedAlert.value) return
  try {
    await navigator.clipboard.writeText(selectedAlert.value.message_text)
    copySuccess.value = true
    setTimeout(() => {
      copySuccess.value = false
    }, 2000)
  } catch (err) {
    console.error('Failed to copy text: ', err)
  }
}

// Watchlist state
const showAddModal = ref(false)
const addTargetTriggerEl = ref(null)
const newTargetValueEl = ref(null)
const newTarget = ref({
  type: 'email',
  value: ''
})
const targets = ref([])
const LIST_PAGE_SIZE = 50
const targetPage = ref(0)
const targetPageCount = computed(() => Math.max(1, Math.ceil(targets.value.length / LIST_PAGE_SIZE)))
const visibleTargets = computed(() =>
  targets.value.slice(targetPage.value * LIST_PAGE_SIZE, (targetPage.value + 1) * LIST_PAGE_SIZE)
)
const watchlistLoading = ref(true)
const watchlistLoaded = ref(false)
const watchlistError = ref('')

// Watchlist sub-tab state
const watchlistSubTab = ref('targets')

// Groups management state
const showAddGroupModal = ref(false)
const addGroupTriggerEl = ref(null)
const newGroupNameEl = ref(null)
const newGroupName = ref('')
const newGroupChatId = ref('')
const groupChatIdError = ref('')
const groups = ref([])
const groupPage = ref(0)
const groupPageCount = computed(() => Math.max(1, Math.ceil(groups.value.length / LIST_PAGE_SIZE)))
const visibleGroups = computed(() =>
  groups.value.slice(groupPage.value * LIST_PAGE_SIZE, (groupPage.value + 1) * LIST_PAGE_SIZE)
)
const groupsLoading = ref(true)
const groupsLoaded = ref(false)
const groupsError = ref('')
const sourceHealthByGroupId = ref({})
const sourceHealthLoading = ref(true)
const sourceHealthRefreshing = ref(false)
const sourceHealthLoaded = ref(false)
const sourceHealthError = ref('')
let sourceHealthRequestVersion = 0
let sourceHealthTimer = null

watch(
  () => targets.value.length,
  () => {
    targetPage.value = Math.min(targetPage.value, targetPageCount.value - 1)
  }
)
watch(
  () => groups.value.length,
  () => {
    groupPage.value = Math.min(groupPage.value, groupPageCount.value - 1)
  }
)

// Bulk import state
const targetFileInput = ref(null)
const groupFileInput = ref(null)
const importFeedback = ref(null)
const actionFeedback = ref('')

const openAddTargetModal = async () => {
  actionFeedback.value = ''
  showAddModal.value = true
  await nextTick()
  newTargetValueEl.value?.focus()
}

const closeAddTargetModal = () => {
  showAddModal.value = false
  nextTick(() => addTargetTriggerEl.value?.focus())
}

const openAddGroupModal = async () => {
  actionFeedback.value = ''
  showAddGroupModal.value = true
  await nextTick()
  newGroupNameEl.value?.focus()
}

const closeAddGroupModal = () => {
  showAddGroupModal.value = false
  nextTick(() => addGroupTriggerEl.value?.focus())
}

const trapModalFocus = (event) => {
  if (event.key !== 'Tab') return

  const focusableElements = [...event.currentTarget.querySelectorAll(
    'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])'
  )]
  if (!focusableElements.length) {
    event.preventDefault()
    return
  }

  const first = focusableElements[0]
  const last = focusableElements[focusableElements.length - 1]
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

const handleModalKeydown = (event) => {
  if (event.key !== 'Escape') return

  if (showContextModal.value) closeContextModal()
  else if (showAddGroupModal.value) closeAddGroupModal()
  else if (showAddModal.value) closeAddTargetModal()
}

const handleDashboardVisibilityChange = () => {
  if (sourceHealthTimer) clearInterval(sourceHealthTimer)
  sourceHealthTimer = null
  if (!document.hidden) {
    loadGroupsStatus()
    sourceHealthTimer = setInterval(loadGroupsStatus, 10_000)
  }
}

onMounted(async () => {
  // Subscribe before any awaited request so alerts arriving during the initial
  // page load are either delivered live or included in the post-connect refresh.
  eventSource = new EventSource(`${config.public.apiBase}/feed/stream`)
  eventSource.onmessage = handleFeedEvent
  eventSource.onopen = () => {
    feedStreamStatus.value = 'connected'
    if (feedLoading.value) feedRefreshAfterOpen = true
    else scheduleFeedLoad({ delay: 0, preserveResults: true })
  }
  eventSource.onerror = () => {
    feedStreamStatus.value = eventSource?.readyState === EventSource.CLOSED
      ? 'disconnected'
      : 'reconnecting'
  }
  eventSource.addEventListener('feed-reset', () => scheduleFeedLoad({ delay: 0 }))
  window.addEventListener('keydown', handleModalKeydown)
  document.addEventListener('visibilitychange', handleDashboardVisibilityChange)

  try {
    const status = await $fetch(`${config.public.apiBase}/system/status`)
    if (status?.stats?.analyzed_messages != null) {
      analyzedMessages.value = status.stats.analyzed_messages
    }
  } catch (error) {
    console.error('Error loading dashboard status:', error)
  }

  await Promise.all([
    loadGroups(),
    loadGroupsStatus(),
    feedLoadTimer
      ? Promise.resolve()
      : loadFeedHistory(++feedRequestVersion)
  ])
  await loadWatchlist()
  handleDashboardVisibilityChange()
})

onUnmounted(() => {
  feedRequestVersion += 1
  sourceHealthRequestVersion += 1
  if (feedLoadTimer) clearTimeout(feedLoadTimer)
  if (sourceHealthTimer) clearInterval(sourceHealthTimer)
  window.removeEventListener('keydown', handleModalKeydown)
  document.removeEventListener('visibilitychange', handleDashboardVisibilityChange)
  if (eventSource) {
    eventSource.close()
  }
})

const escapeRegExp = (value) => String(value).replace(/[-/\\^$*+?.()|[\]{}]/g, '\\$&')

// Returns inert text segments plus the matched target, so the template can
// render <mark> without ever injecting message content as HTML.
const highlightTarget = (text, target) => {
  const source = text == null ? '' : String(text)
  if (!source) return [{ text: '', match: false }]
  if (!target) return [{ text: source, match: false }]

  const regex = new RegExp(`(${escapeRegExp(target)})`, 'gi')
  const parts = []
  let lastIndex = 0

  for (const match of source.matchAll(regex)) {
    if (match.index > lastIndex) {
      parts.push({ text: source.slice(lastIndex, match.index), match: false })
    }
    parts.push({ text: match[0], match: true })
    lastIndex = match.index + match[0].length
  }

  if (lastIndex < source.length) {
    parts.push({ text: source.slice(lastIndex), match: false })
  }

  return parts.length ? parts : [{ text: source, match: false }]
}

// Watchlist methods
const loadAllPages = async (path) => {
  const pageSize = 500
  const results = []
  let skip = 0
  while (true) {
    const page = await $fetch(`${config.public.apiBase}/${path}`, {
      query: { limit: pageSize, skip }
    })
    if (!Array.isArray(page)) break
    results.push(...page)
    if (page.length < pageSize) break
    skip += page.length
  }
  return results
}

const loadWatchlist = async () => {
  watchlistLoading.value = true
  watchlistError.value = ''
  try {
    const data = await loadAllPages('watchlist/')
    targets.value = data.map(item => ({
      ...item,
      type: item.target_type,
      added_at: new Date(item.added_at).toISOString().split('T')[0]
    })).reverse()
    watchlistLoaded.value = true
  } catch (e) {
    console.error('Failed to load watchlist', e)
    watchlistError.value = 'Não foi possível carregar os alvos monitorados.'
  } finally {
    watchlistLoading.value = false
  }
}

const loadGroups = async () => {
  groupsLoading.value = true
  groupsError.value = ''
  try {
    const data = await loadAllPages('groups/')
    groups.value = data
    monitoredGroups.value = data.length
    groupsLoaded.value = true
  } catch (e) {
    console.error('Failed to load groups', e)
    groupsError.value = 'Não foi possível carregar os grupos monitorados.'
  } finally {
    groupsLoading.value = false
  }
}

const sourceHealthInfo = (groupId) => {
  const report = sourceHealthByGroupId.value[String(groupId)]
  const status = report?.status || 'unknown'
  const statuses = {
    ready: {
      status: 'ready',
      label: 'Pronta',
      description: 'Fonte identificada, acessível e pronta para monitoramento. Este estado não indica atividade recente.'
    },
    unknown: {
      status: 'unknown',
      label: 'Sem confirmação',
      description: 'Sem relatório atual da fonte ou worker sem heartbeat recente. Isso não significa falha nem ausência de atividade.'
    },
    access_error: {
      status: 'access-error',
      label: 'Sem acesso',
      description: 'O worker não confirmou acesso ativo a esta fonte. Verifique se a conta do Telegram participa do grupo/canal.'
    },
    unresolved: {
      status: 'unresolved',
      label: 'Não identificada',
      description: 'O worker não conseguiu identificar esta fonte no Telegram. Confira o nome ou Chat ID configurado.'
    },
    error: {
      status: 'error',
      label: 'Falha ao verificar',
      description: 'O worker encontrou um erro ao verificar esta fonte.'
    }
  }
  const result = statuses[status] || statuses.unknown
  if (
    status === 'error'
    && typeof report?.detail_code === 'string'
    && report.detail_code.startsWith('transient_')
  ) {
    return {
      ...result,
      description: 'Falha temporária na verificação. O último ID confirmado continua monitorado enquanto o worker tenta novamente.'
    }
  }
  return result
}

const loadGroupsStatus = async () => {
  const requestVersion = ++sourceHealthRequestVersion
  sourceHealthRefreshing.value = true
  if (!sourceHealthLoaded.value) sourceHealthLoading.value = true

  try {
    const result = await $fetch(`${config.public.apiBase}/groups/status`)
    if (requestVersion !== sourceHealthRequestVersion) return
    if (!Array.isArray(result?.sources)) {
      throw new Error('Resposta inválida ao carregar a saúde das fontes.')
    }

    sourceHealthByGroupId.value = Object.fromEntries(
      result.sources
        .filter(source => source?.id != null)
        .map(source => [String(source.id), {
          status: source.status,
          detail_code: source.detail_code
        }])
    )
    sourceHealthLoaded.value = true
    sourceHealthError.value = ''
  } catch (error) {
    if (requestVersion !== sourceHealthRequestVersion) return
    console.error('Failed to load group source health', error)
    sourceHealthByGroupId.value = {}
    sourceHealthError.value = 'Não foi possível carregar a saúde das fontes.'
  } finally {
    if (requestVersion === sourceHealthRequestVersion) {
      sourceHealthLoading.value = false
      sourceHealthRefreshing.value = false
    }
  }
}

const getPlaceholder = () => {
  if (newTarget.value.type === 'email') return 'exemplo@empresa.com.br'
  if (newTarget.value.type === 'domain') return 'empresa.com.br'
  if (newTarget.value.type === 'cpf') return '000.000.000-00'
  return ''
}

const addTarget = async () => {
  actionFeedback.value = ''
  try {
    await $fetch(`${config.public.apiBase}/watchlist/`, {
      method: 'POST',
      body: {
        target_type: newTarget.value.type,
        value: newTarget.value.value
      }
    })
    await loadWatchlist()
    newTarget.value.value = ''
    closeAddTargetModal()
  } catch (e) {
    console.error('Failed to add target', e)
    actionFeedback.value = apiErrorMessage(e, 'Erro ao adicionar alvo.')
  }
}

const removeTarget = async (target) => {
  if (!window.confirm(`Remover o alvo “${target.value}” da watchlist? As próximas mensagens com esse alvo deixarão de gerar alertas.`)) return
  actionFeedback.value = ''
  try {
    await $fetch(`${config.public.apiBase}/watchlist/${target.id}`, {
      method: 'DELETE'
    })
    targets.value = targets.value.filter(t => t.id !== target.id)
  } catch (e) {
    console.error('Failed to delete target', e)
    actionFeedback.value = 'Erro ao remover o alvo. Tente novamente.'
  }
}

const addGroup = async () => {
  actionFeedback.value = ''
  const telegramChatId = newGroupChatId.value.trim()
  if (telegramChatId && !/^-?\d+$/.test(telegramChatId)) {
    groupChatIdError.value = 'Informe um Chat ID numérico válido, como -1001234567890, ou deixe o campo vazio.'
    return
  }

  if (!newGroupName.value.trim()) return
  try {
    const created = await $fetch(`${config.public.apiBase}/groups/`, {
      method: 'POST',
      body: {
        name: newGroupName.value,
        telegram_chat_id: telegramChatId || null
      }
    })
    groups.value.push(created)
    monitoredGroups.value = groups.value.length
    groupsLoaded.value = true
    groupsError.value = ''
    newGroupName.value = ''
    newGroupChatId.value = ''
    groupChatIdError.value = ''
    closeAddGroupModal()
    await loadGroupsStatus()
  } catch (e) {
    console.error('Failed to add group', e)
    actionFeedback.value = apiErrorMessage(e, 'Erro ao adicionar grupo.')
  }
}

const removeGroup = async (group) => {
  if (!window.confirm(`Remover “${group.name}” dos grupos monitorados? O Harpia deixará de acompanhar novas mensagens deste grupo.`)) return
  actionFeedback.value = ''
  try {
    await $fetch(`${config.public.apiBase}/groups/${group.id}`, {
      method: 'DELETE'
    })
    groups.value = groups.value.filter(g => g.id !== group.id)
    monitoredGroups.value = groups.value.length
    await loadGroupsStatus()
  } catch (e) {
    console.error('Failed to delete group', e)
    actionFeedback.value = 'Erro ao remover o grupo. Tente novamente.'
  }
}

const clearImportFeedback = () => {
  importFeedback.value = null
}

const switchWatchlistSubTab = (tab) => {
  watchlistSubTab.value = tab
  clearImportFeedback()
}

const triggerTargetImport = () => {
  clearImportFeedback()
  targetFileInput.value?.click()
}

const triggerGroupImport = () => {
  clearImportFeedback()
  groupFileInput.value?.click()
}

const readFileAsText = (file) => new Promise((resolve, reject) => {
  const reader = new FileReader()
  reader.onload = () => resolve(String(reader.result || '').replace(/^\uFEFF/, ''))
  reader.onerror = () => reject(reader.error)
  reader.readAsText(file)
})

const inferTargetType = (value) => {
  if (!value || /\s/.test(value)) return null
  if (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)) return 'email'
  if (/^\d{3}\.?\d{3}\.?\d{3}-?\d{2}$/.test(value)) return 'cpf'
  return 'domain'
}

const buildImportSummary = (label, result, extraInvalid = 0) => {
  const parts = [`${result.added_count} ${label}(s) adicionado(s)`]
  if (result.skipped_duplicates_count) {
    parts.push(`${result.skipped_duplicates_count} duplicado(s) ignorado(s)`)
  }
  const invalidCount = (result.invalid_count || 0) + extraInvalid
  if (invalidCount) {
    parts.push(`${invalidCount} inválido(s) ignorado(s)`)
  }
  return parts.join(', ') + '.'
}

const handleTargetFile = async (event) => {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return

  clearImportFeedback()
  try {
    const text = await readFileAsText(file)
    const lines = text.split(/\r?\n/).map(line => line.trim()).filter(Boolean)
    const items = []
    let ignored = 0

    for (const line of lines) {
      const target_type = inferTargetType(line)
      if (!target_type) {
        ignored += 1
        continue
      }
      items.push({ target_type, value: line })
    }

    if (!items.length) {
      importFeedback.value = {
        type: 'error',
        message: ignored
          ? `Nenhum alvo válido encontrado (${ignored} linha(s) inválida(s)).`
          : 'O arquivo está vazio.'
      }
      return
    }

    const result = await $fetch(`${config.public.apiBase}/watchlist/bulk`, {
      method: 'POST',
      body: { items }
    })

    await loadWatchlist()
    importFeedback.value = {
      type: (result.invalid_count || ignored) ? 'warning' : 'success',
      message: buildImportSummary('alvo', result, ignored)
    }
  } catch (e) {
    console.error('Failed to import targets', e)
    importFeedback.value = {
      type: 'error',
      message: apiErrorMessage(e, 'Erro ao importar alvos.')
    }
  }
}

const handleGroupFile = async (event) => {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return

  clearImportFeedback()
  try {
    const text = await readFileAsText(file)
    const items = text.split(/\r?\n/).map(line => line.trim()).filter(Boolean)

    if (!items.length) {
      importFeedback.value = { type: 'error', message: 'O arquivo está vazio.' }
      return
    }

    const result = await $fetch(`${config.public.apiBase}/groups/bulk`, {
      method: 'POST',
      body: { items }
    })

    await loadGroups()
    await loadGroupsStatus()
    importFeedback.value = {
      type: result.invalid_count ? 'warning' : 'success',
      message: buildImportSummary('grupo', result)
    }
  } catch (e) {
    console.error('Failed to import groups', e)
    importFeedback.value = {
      type: 'error',
      message: apiErrorMessage(e, 'Erro ao importar grupos.')
    }
  }
}
</script>

<style scoped>
.dashboard {
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.dashboard-header-container {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  margin-bottom: 24px;
}

.dashboard-header-container .page-title {
  margin-bottom: 0;
}

.dashboard-header-actions {
  display: flex;
  align-items: center;
  gap: 16px;
}

.stream-status {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--text-muted);
  font-family: var(--font-mono);
  font-size: var(--fs-label);
}

.stream-status-dot {
  width: 8px;
  height: 8px;
  flex: 0 0 8px;
  border-radius: 50%;
  background: currentColor;
}

.stream-connected {
  color: var(--success);
}

.stream-reconnecting,
.stream-connecting {
  color: var(--warning);
}

.stream-disconnected {
  color: var(--danger);
}

.dashboard-tabs {
  margin-bottom: 0;
}

.dashboard-grid {
  flex: 1;
  min-height: 0;
  align-items: stretch;
}

.col-feed {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  min-width: 0;
}

.col-watchlist {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  min-width: 0;
}

.metrics {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 16px;
  margin-bottom: 24px;
}

.metric-card {
  background-color: var(--surface-1);
  border: 1px solid var(--border-color);
  padding: 24px;
  display: flex;
  flex-direction: column;
}

.metric-value {
  font-size: var(--fs-h1);
  color: var(--text-main);
  margin-bottom: 8px;
}

.metric-value.highlight {
  color: var(--primary);
  text-shadow: 0 0 10px rgba(255, 184, 0, 0.3);
}

.metric-label {
  color: var(--text-muted);
}

/* Feed Filters styles */
.feed-filters {
  display: flex;
  flex-direction: column;
  gap: 16px;
  margin-bottom: 16px;
  background-color: var(--surface-1);
  border: 1px solid var(--border-color);
  padding: 16px;
}

.feed-filter-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.feed-filter-field {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  color: var(--text-muted);
}

.feed-filter-field .form-input {
  min-width: 0;
  padding: 9px 10px;
  font-size: var(--fs-label);
}

.feed-filter-summary {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  color: var(--text-muted);
}

.feed-filter-summary .data-mono {
  font-size: var(--fs-label);
  line-height: 1.4;
}

.feed-filter-summary .btn {
  flex: 0 0 auto;
  font-size: var(--fs-label);
}

.feed-filter-summary .btn:disabled,
.feed-pagination .btn:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.feed-container {
  padding: 0;
  overflow: hidden;
  flex: 1;
  min-height: 0;
  border: 1px solid var(--border-color);
  background-color: var(--surface-1);
  display: flex;
  flex-direction: column;
}

.feed {
  flex: 1;
  overflow-y: auto;
  min-height: 0;
  padding-right: 4px;
}

.feed-message {
  flex: 1;
  min-height: 180px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 24px;
  color: var(--text-muted);
  text-align: center;
}

.feed-error {
  color: var(--danger);
}

.feed-error p {
  margin: 0;
}

.feed-pagination {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border-top: 1px solid var(--border-color);
  background-color: var(--surface-1);
}

.list-pagination {
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border-top: 1px solid var(--border-color);
}

.list-pagination .data-mono {
  color: var(--text-muted);
  font-size: var(--fs-label);
  text-align: center;
}

.list-pagination .btn {
  font-size: var(--fs-label);
}

.feed-pagination .data-mono {
  color: var(--text-muted);
  font-size: var(--fs-label);
  text-align: center;
}

.feed-pagination .btn {
  font-size: var(--fs-label);
}

.alert-item {
  border-bottom: 1px solid var(--border-color);
  background-color: var(--surface-1);
  position: relative;
  overflow: hidden;
  padding: 20px 24px;
  transition: background-color 0.2s ease;
}

.alert-item:last-child {
  border-bottom: none;
}

.alert-item:hover {
  background-color: var(--surface-2);
}

.alert-item::before {
  content: '';
  position: absolute;
  top: 0; left: 0; bottom: 0; width: 4px;
  background: repeating-linear-gradient(
    45deg,
    var(--primary),
    var(--primary) 10px,
    #000000 10px,
    #000000 20px
  );
}

.alert-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
  padding-bottom: 16px;
  border-bottom: 1px solid var(--surface-2);
}

.alert-meta {
  display: flex;
  align-items: center;
  gap: 12px;
}

.time {
  color: var(--text-muted);
  font-size: var(--fs-label);
}

.group-info {
  color: var(--text-muted);
}

.message-text {
  font-family: var(--font-sans);
  font-size: var(--fs-body);
  line-height: 1.6;
  color: var(--text-main);
}

:deep(mark) {
  background-color: rgba(255, 184, 0, 0.2);
  color: var(--primary);
  padding: 0 4px;
  font-weight: 600;
  border: 1px solid var(--primary);
}

.alert-footer {
  margin-top: 20px;
  display: flex;
  justify-content: flex-end;
}

/* Watchlist Column Styles */
.watchlist-section {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  min-width: 0;
  width: 100%;
}

.watchlist-section .header-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 24px;
}

.header-buttons {
  display: flex;
  align-items: center;
  gap: 12px;
}

.hidden-file-input {
  display: none;
}

.import-feedback {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  margin-bottom: 16px;
  border: 1px solid var(--border-color);
  background-color: var(--surface-1);
  color: var(--text-main);
  font-family: var(--font-mono);
  font-size: var(--fs-label);
}

.action-feedback {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  margin-bottom: 16px;
  border: 1px solid var(--danger);
  background-color: var(--surface-1);
  color: var(--danger);
  font-family: var(--font-mono);
  font-size: var(--fs-label);
}

.import-feedback.success {
  border-color: var(--success);
  color: var(--success);
}

.import-feedback.warning {
  border-color: var(--warning);
  color: var(--warning);
}

.import-feedback.error {
  border-color: var(--danger);
  color: var(--danger);
}

.watchlist-section .section-title {
  font-size: var(--fs-h3);
  font-weight: 700;
  letter-spacing: 0.05em;
  margin-bottom: 0;
}

.section-title-tabs {
  display: flex;
  gap: 20px;
}

.section-tab-btn {
  background: transparent;
  border: none;
  color: var(--text-muted);
  font-family: var(--font-display);
  font-size: var(--fs-h3);
  font-weight: 700;
  letter-spacing: 0.05em;
  padding: 0 0 6px 0;
  cursor: pointer;
  border-bottom: 2px solid transparent;
  text-transform: uppercase;
  transition: all 0.2s ease;
}

.section-tab-btn:hover {
  color: var(--text-main);
}

.section-tab-btn.active {
  color: var(--primary);
  border-bottom-color: var(--primary);
}

.table-container {
  padding: 0;
  overflow: auto;
  flex: 1;
  min-height: 0;
  min-width: 0;
  width: 100%;
  border: 1px solid var(--border-color);
  background-color: var(--surface-1);
}

.list-message {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding: 16px;
  border-bottom: 1px solid var(--border-color);
  color: var(--text-muted);
  font-size: var(--fs-label);
}

.list-error {
  color: var(--danger);
}

.list-stale-warning {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--warning);
  color: var(--warning);
  font-size: var(--fs-label);
}

.list-stale-warning .btn {
  font-size: var(--fs-label);
}

.target-table {
  width: 100%;
  border-collapse: collapse;
  text-align: left;
}

.target-table th, .target-table td {
  padding: 16px 24px;
  border-bottom: 1px solid var(--surface-2);
  white-space: nowrap;
}

.target-table th {
  color: var(--text-muted);
  background-color: #0A0A0A;
  position: sticky;
  top: 0;
  z-index: 1;
  box-shadow: inset 0 -1px 0 var(--border-color);
}

.target-table tbody tr:hover {
  background-color: var(--surface-2);
}

.text-muted {
  color: var(--text-muted);
}

.status-indicator {
  display: flex;
  align-items: center;
  gap: 8px;
}

.source-health-summary {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--border-color);
}

.group-chat-id-help,
.group-chat-id-error {
  margin: 8px 0 0;
  font-size: var(--fs-label);
  line-height: 1.5;
}

.group-chat-id-help {
  color: var(--text-muted);
}

.group-chat-id-error {
  color: var(--danger);
}

.source-health-explainer,
.source-health-refreshing {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--fs-label);
  line-height: 1.5;
  white-space: normal;
}

.source-health-refreshing {
  color: var(--primary);
}

.source-health-error {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 8px 10px;
  border: 1px solid var(--danger);
  color: var(--danger);
  font-size: var(--fs-label);
}

.source-health-error .btn {
  flex: 0 0 auto;
  font-size: var(--fs-label);
}

.source-health-badge {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--text-muted);
  font-size: var(--fs-label);
}

.source-health-badge .dot {
  flex: 0 0 6px;
  background-color: currentColor;
}

.source-health-ready {
  color: var(--success);
}

.source-health-access-error,
.source-health-error-badge {
  color: var(--danger);
}

.source-health-unresolved {
  color: var(--warning);
}

.source-health-pending {
  color: var(--text-muted);
}

.dot {
  width: 6px;
  height: 6px;
  border-radius: 2px;
}

.actions {
  display: flex;
  gap: 8px;
}

.btn-icon {
  min-height: 40px;
  padding: 8px 10px;
  background: none;
  border: 1px solid var(--border-color);
  cursor: pointer;
  color: var(--text-muted);
  font-family: var(--font-sans);
  font-size: var(--fs-label);
  transition: color 0.2s;
}

.btn-icon:hover {
  color: var(--danger);
}

.form-actions {
  display: flex;
  gap: 12px;
  margin-top: 24px;
  justify-content: flex-end;
}

.modal-action-error {
  margin: 0 0 16px;
  color: var(--danger);
  font-size: var(--fs-label);
}

/* Context Modal custom styles */
.context-modal {
  max-width: 680px;
  width: 95%;
  display: flex;
  flex-direction: column;
  max-height: 85vh;
  overflow-y: auto;
}

.context-modal .modal-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 20px;
  border-bottom: 1px solid var(--border-color);
  padding-bottom: 12px;
}

.context-modal .modal-title {
  margin-bottom: 0;
}

.btn-close {
  background: transparent;
  border: none;
  color: var(--text-muted);
  font-size: 24px;
  cursor: pointer;
  line-height: 1;
}

.btn-close:hover {
  color: var(--danger);
}

.modal-meta-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 16px;
  background-color: var(--surface-2);
  border: 1px solid var(--border-color);
  padding: 16px;
  margin-bottom: 20px;
}

.meta-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.meta-label {
  font-size: var(--fs-label);
  color: var(--text-muted);
}

.meta-value {
  font-size: var(--fs-body);
  color: var(--text-main);
  word-break: break-all;
}

.modal-body-content {
  display: flex;
  flex-direction: column;
  gap: 8px;
  flex: 1;
  min-height: 0;
  margin-bottom: 20px;
}

.message-content-wrapper {
  flex: 1;
  background-color: var(--bg-color);
  border: 1px solid var(--border-color);
  padding: 16px;
  overflow-y: auto;
  min-height: 150px;
  max-height: 350px;
}

.message-pre {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: var(--font-sans);
  font-size: var(--fs-body);
  line-height: 1.5;
  color: var(--text-main);
}

.message-pre code {
  font-family: inherit;
}

.replied-message {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  margin-bottom: 4px;
  border: 1px solid var(--border-color);
  background-color: var(--surface-1);
}

.replied-message-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.replied-message-header .btn {
  flex: 0 0 auto;
  font-size: var(--fs-label);
}

.replied-message-header .btn:disabled {
  cursor: wait;
  opacity: 0.6;
}

.reply-context-feedback {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--fs-label);
  line-height: 1.5;
}

.reply-context-error {
  color: var(--danger);
}

.reply-context-result {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.reply-context-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  color: var(--text-muted);
  font-size: var(--fs-label);
}

.reply-message-wrapper {
  flex: initial;
  min-height: 80px;
  max-height: 220px;
}

.reply-context-link {
  align-self: flex-start;
  color: var(--primary);
  font-size: var(--fs-label);
  text-decoration: underline;
  text-underline-offset: 3px;
}

@media (max-width: 768px) {
  .dashboard {
    height: auto;
    min-height: 100%;
    overflow: visible;
  }

  .dashboard-header-container {
    align-items: flex-start;
    flex-direction: column;
    margin-bottom: 16px;
  }

  .dashboard-header-actions {
    width: 100%;
    align-items: flex-start;
    justify-content: space-between;
    flex-wrap: wrap;
  }

  .dashboard-grid {
    display: block;
    flex: initial;
  }

  .dashboard-grid > .col-feed:not(.active-tab),
  .dashboard-grid > .col-watchlist:not(.active-tab) {
    display: none;
  }

  .dashboard-grid > .col-feed.active-tab,
  .dashboard-grid > .col-watchlist.active-tab {
    display: flex;
    height: auto;
  }

  .metrics {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
    margin-bottom: 16px;
  }

  .metric-card {
    min-width: 0;
    padding: 12px;
  }

  .metric-value {
    font-size: 22px;
  }

  .metric-label {
    font-size: 11px;
    line-height: 1.3;
  }

  .feed-container {
    min-height: 50vh;
    flex: none;
  }

  .feed {
    max-height: 55vh;
  }

  .watchlist-section {
    height: auto;
  }

  .table-container {
    min-height: 45vh;
    max-height: 65vh;
    flex: none;
  }
}

@media (max-width: 900px) {
  .feed-filter-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 600px) {
  .feed-filter-grid {
    grid-template-columns: 1fr;
  }

  .feed-filter-summary,
  .feed-pagination {
    align-items: stretch;
    flex-direction: column;
  }

  .feed-pagination .data-mono {
    order: -1;
  }

  .replied-message-header {
    align-items: stretch;
    flex-direction: column;
  }

  .dashboard-header-actions {
    flex-direction: column;
  }

  .dashboard-tabs {
    width: 100%;
  }

  .dashboard-tabs .tab-btn {
    flex: 1;
  }

  .watchlist-section .header-actions,
  .header-buttons {
    align-items: stretch;
    flex-direction: column;
  }

  .header-buttons .btn {
    width: 100%;
  }

  .target-table th,
  .target-table td {
    padding: 12px;
  }
}
</style>
