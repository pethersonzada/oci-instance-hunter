# OCI Instance Hunter

Automação em Python e GitHub Actions para preencher a franquia Always Free da Oracle Cloud na home region, sem alterar máquinas existentes.

## Estratégia

- Agendamento a cada quatro horas, no minuto 17 (UTC), até 350 minutos de busca e limite do job de 355 minutos. Alterações no código, testes ou workflow em main também disparam um ciclo. O GitHub pode atrasar ou omitir agendamentos; uma execução pode aguardar outra, sem buscas simultâneas.
- Busca ARM e AMD no mesmo ciclo. Prioridade inicial: A1 Flex 2 OCPUs/12 GB, 1 OCPU/6 GB, 1 OCPU/4 GB, depois E2.1.Micro. Após uma criação, recalcula os recursos restantes e prioriza aproveitar a RAM restante com uma segunda ARM, se houver OCPU e disco.
- Limites conservadores: 2 OCPUs/12 GB ARM somados, duas AMD Micro de 1 GB, 200 GB de volumes incluindo os existentes e boot de 50 GB por VM. Uma ARM de 2 OCPUs pode coexistir com duas Micro; duas ARM de 1 OCPU também podem coexistir com duas Micro se houver armazenamento. Não promete quatro máquinas se volumes existentes consumirem a franquia.
- Rotação de perfis/domínios após falta de capacidade; mínimo de 90 segundos entre tentativas e backoff progressivo para 429, respeitando Retry-After em segundos.
- Após uma VM RUNNING, atualiza o inventário e só continua quando a nova VM e o aumento de pelo menos 50 GB de armazenamento forem visíveis. Se houver provisionamento pendente ou erro incerto, não cria outras neste ciclo. Inventário também é atualizado a cada 15 minutos.
- Verifica home region, classificação gratuita do shape, imagens Ubuntu 22.04 de plataforma e uso regional antes de criar. Erros de inventário bloqueiam novas criações. Não é garantia de faturamento zero em contas pagas, uso externo concorrente ou serviços não cobertos pela franquia.
- Sai com código 0 ao terminar normalmente o tempo de busca (mesmo sem novas VMs) ou quando não há franquia útil restante; 2 para interrupções de segurança, provisionamento incerto ou ausência de opção validada; 1 para erro. Um workflow verde não confirma criação: confira o log real da etapa Executar ciclo de busca e o estado RUNNING. Continua nos próximos agendamentos. Não exclui, redimensiona ou modifica VMs existentes.

## Secrets existentes

Settings > Secrets and variables > Actions: OCI_USER, OCI_PRIVATE_KEY, OCI_FINGERPRINT, OCI_TENANCY, OCI_COMPARTMENT, OCI_SUBNET_ID, SSH_PUBLIC_KEY e OCI_REGION (opcional; padrão sa-saopaulo-1).

A identidade OCI precisa listar compartimentos, instâncias, volumes, regiões, limites, imagens e shapes na home region, consultar a subnet e criar instâncias. Mantenha a conta gratuita.

## Execução

Actions > OCI Instance Hunter > Run workflow, ou aguarde o agendamento existente. ARM e AMD habilitadas automaticamente. Testes unitários sem chamadas reais à OCI são executados antes da busca.

[Documentação Always Free](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
