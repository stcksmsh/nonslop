# Laid over the agent image the runner renders from its own docker.j2, under the same tag.
ARG AGENT_IMAGE
FROM ${AGENT_IMAGE}
USER root
RUN rm -rf /opt/plugins /opt/setup
COPY plugins /opt/plugins
COPY setup /opt/setup
RUN chmod -R a+rX /opt/plugins /opt/setup && chmod a+x /opt/setup/claude-arm
USER agent
