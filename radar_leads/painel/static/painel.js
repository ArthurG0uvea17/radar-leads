// Painel local do radar-leads (D-051). Sem dependências e sem nada que envie mensagem.
"use strict";

document.addEventListener("DOMContentLoaded", () => {
  // Filtros da tabela: trocar um select já aplica o filtro.
  for (const select of document.querySelectorAll("form[data-auto] select")) {
    select.addEventListener("change", () => select.form.requestSubmit());
  }

  // Copiar o rascunho para a área de transferência (só no seu computador; nada sai daqui).
  for (const botao of document.querySelectorAll("button[data-copiar]")) {
    botao.addEventListener("click", async () => {
      const campo = document.getElementById(botao.dataset.copiar);
      if (!campo) return;
      const original = botao.textContent;
      let copiado = false;
      try {
        await navigator.clipboard.writeText(campo.value);
        copiado = true;
      } catch {
        // sem permissão para a área de transferência: seleciona o texto e tenta o jeito antigo
        campo.select();
        copiado = document.execCommand && document.execCommand("copy");
      }
      botao.textContent = copiado ? "Copiado" : "Selecionado: use Ctrl+C";
      setTimeout(() => { botao.textContent = original; }, 2500);
    });
  }

  // Decisão de candidato: pede confirmação (o painel não desfaz) e trava os botões enquanto o site é reinspecionado.
  for (const form of document.querySelectorAll("form[data-decisao]")) {
    form.addEventListener("submit", (evento) => {
      if (!window.confirm(form.dataset.decisao)) {
        evento.preventDefault();
        return;
      }
      for (const botao of document.querySelectorAll("form[data-decisao] button")) botao.disabled = true;
      const botao = form.querySelector("button");
      if (botao) botao.textContent = "Decidindo… (reinspecionando o site)";
    });
  }

  nova_busca();
  andamento();
});

// Nova busca: o CNPJ só existe no Brasil; escolher uma cidade já usada preenche a região e o país.
function nova_busca() {
  const form = document.getElementById("form-busca");
  if (!form) return;
  const pais = document.getElementById("busca-pais");
  const cidade = document.getElementById("busca-cidade");
  const regiao = document.getElementById("busca-regiao");
  const so_brasil = form.querySelectorAll("input[data-so-brasil]");

  const ajustar_fontes = () => {
    const brasil = pais.value === "BR";
    for (const caixa of so_brasil) {
      if (caixa.dataset.indisponivel === undefined) caixa.dataset.indisponivel = caixa.disabled ? "1" : "";
      if (caixa.dataset.indisponivel) continue;
      if (!brasil && !caixa.disabled) {
        caixa.dataset.marcada = caixa.checked ? "1" : "";  // volta como estava se o país voltar para o Brasil
        caixa.checked = false;
      } else if (brasil && caixa.disabled) {
        caixa.checked = caixa.dataset.marcada === "1";
      }
      caixa.disabled = !brasil;
    }
  };
  pais.addEventListener("change", ajustar_fontes);
  ajustar_fontes();

  cidade.addEventListener("change", () => {
    const opcao = [...document.querySelectorAll("#cidades-usadas option")].find((o) => o.value === cidade.value);
    if (!opcao) return;
    if (opcao.dataset.regiao) regiao.value = opcao.dataset.regiao;
    if (opcao.dataset.pais && [...pais.options].some((o) => o.value === opcao.dataset.pais)) {
      pais.value = opcao.dataset.pais;
      ajustar_fontes();
    }
  });
}

// Andamento da busca: busca as linhas novas a cada 1,5 s; quando termina, recarrega para mostrar o resultado.
function andamento() {
  const caixa = document.getElementById("andamento");
  if (!caixa || caixa.dataset.estado !== "rodando") return;
  const log = document.getElementById("andamento-log");
  let desde = Number(caixa.dataset.linhas) || 0;

  const atualizar = async () => {
    try {
      const resp = await fetch(`${caixa.dataset.url}?desde=${desde}`, { cache: "no-store" });
      if (resp.ok) {
        const dados = await resp.json();
        if (Array.isArray(dados.linhas) && dados.linhas.length) {
          const perto_do_fim = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
          log.append(document.createTextNode(dados.linhas.map((l) => `${l}\n`).join("")));
          if (perto_do_fim) log.scrollTop = log.scrollHeight;
        }
        desde = Number(dados.total_linhas) || desde;
        if (dados.estado !== "rodando") {
          window.location.reload();
          return;
        }
      }
    } catch {
      // painel fechado ou reiniciado: tenta de novo no próximo ciclo
    }
    setTimeout(atualizar, 1500);
  };
  setTimeout(atualizar, 1500);
}
