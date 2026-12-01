# OCI Instance Hunter

Automação em Python e GitHub Actions para provisionar uma única VM na Oracle Cloud, priorizando a franquia Always Free na home region.

## Estratégia

- Ciclos agendados a cada seis horas (UTC), com busca por até 350 minutos e limite do job de 355 minutos. O GitHub pode atrasar ou deixar de executar agendamentos.
- Ordem padrão: Ampere A1 Flex 2 OCPUs/12 GB, 1 OCPU/6 GB e 1 OCPU/4 GB. AMD E2.1.Micro (1 GB) é alternativa opcional no disparo manual, para não encerrar a busca ARM com uma máquina pequena.
- Rotação de perfis e domínios compatíveis após falta de capacidade; espera mínima de 90 segundos e backoff progressivo para HTTP 429, respeitando Retry-After quando informado em segundos.
- Uma instância por vez: identifica máquinas anteriores pelo nome ou tag, inclusive paradas/provisionando. Erros incertos interrompem o ciclo.
- Antes de criar: confere home region, shapes com classificação gratuita, imagens Ubuntu 22.04 de plataforma, uso regional de A1 e volumes, e limita o disco de boot a 50 GB. Se não conseguir verificar o inventário, interrompe. Os limites conservadores são 2 OCPUs/12 GB A1, até duas Micro e 200 GB combinados de volumes; consulte a documentação vigente da Oracle. Não é uma garantia de faturamento zero em contas pagas ou com uso externo concorrente.
- Código de saída 0 apenas para instância RUNNING; 2 para ciclo sem VM confirmada ou provisionamento pendente; 1 para erro. O agendamento continua normalmente após uma falha.
- Não altera, exclui ou redimensiona outras máquinas.

## Secrets existentes

Configure em Settings > Secrets and variables > Actions: OCI_USER, OCI_PRIVATE_KEY, OCI_FINGERPRINT, OCI_TENANCY, OCI_COMPARTMENT, OCI_SUBNET_ID, SSH_PUBLIC_KEY e OCI_REGION (opcional; padrão sa-saopaulo-1).

A identidade OCI precisa listar os compartimentos, instâncias, volumes, regiões, limites, imagens e shapes na home region, consultar a subnet e criar a instância. Se faltar permissão, o script falha de forma conservadora. Mantenha a conta gratuita, não altere a modalidade de faturamento.

## Execução

O workflow usa `cron: '0 */6 * * *'`. Também pode ser disparado em Actions > OCI Instance Hunter > Run workflow. Para aceitar a Micro, selecione allow_micro. Uma VM menor encontrada encerra a busca; uma ampliação posterior depende da disponibilidade OCI.

Os testes unitários validam as regras sem chamadas reais à OCI.

[Documentação Always Free](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
