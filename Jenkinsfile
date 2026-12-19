node {
    properties([disableConcurrentBuilds()])
    def IMAGE_NAME = "dynreact-oss-shortterm"
    def IMAGE_TAG = "latest"
    def BUILD_IMAGE_TAG = "build-${env.BUILD_ID}"
    def LOCAL_REGISTRY = "192.168.110.176:5000/"

    env.IMAGE_NAME = IMAGE_NAME
    env.LOCAL_REGISTRY = LOCAL_REGISTRY
    env.BUILD_IMAGE_TAG = BUILD_IMAGE_TAG
    env.LATEST_IMAGE_TAG = IMAGE_TAG
    // Use an immutable tag throughout this run; latest remains a convenience alias.
    env.IMAGE_TAG = BUILD_IMAGE_TAG
    env.SHORT_TERM_PLANNING_PARAMS = "default+file:/repo/ShortTermPlanning/tests/stp_context_oss_test.json"
    env.EXPECTED_STP_PROFILE = "oss"
    env.CONTAINER_NAME_PREFIX = "JENKINS_OSS_TEST_${env.BUILD_ID}"
    // Keep parent groups and maintenance isolated from other jobs and builds.
    def messagingContext = "${env.BUILD_TAG}".replaceAll('[^A-Za-z0-9_-]', '-').take(100) + "-${env.BUILD_ID}"
    env.TEST_KAFKA_TOPIC_PREFIX = "Dynreact_OSS-TEST-${messagingContext}"
    env.TEST_TOPIC_GEN = "DynReact-OSS-TEST-${messagingContext}-Gen"
    env.TEST_TOPIC_CALLBACK = "DynReact-OSS-TEST-${messagingContext}-Callback"
    env.DOCKER_NETWORK = "host"
    env.PERF_URL = "http://192.168.111.11:5027"
    env.TRANSPORT_TIMES_URL = "default+file:/repo/DynReActService/data/site.json"

    env.SNAPSHOT_VERSION = "2024-12-31T11:00:00Z"
    env.SCENARIO_4_5_EQUIPMENT = "7" // One Equipment, One Material
    env.SCENARIO_6_EQUIPMENT = "7" // One Equipment, Two Material
    env.SCENARIO_7_EQUIPMENTS = "6 7" // Two Equipments, One Material
    env.SCENARIO_8_EQUIPMENTS = "6 7" // Two Equipments, shared material
    env.SCENARIO_8_ORDER_ID = "order7"

     // Wrap all secret text credentials at once
    withCredentials([
        string(credentialsId: 'LOCAL_REGISTRY', variable: 'REGISTRY'),
        string(credentialsId: 'KAFKA_IP', variable: 'KAFKA_IP_SECRET'),
        string(credentialsId: 'LOG_FILE_PATH', variable: 'LOG_FILE_PATH_SECRET'),
        string(credentialsId: 'OSS_REST_URL', variable: 'REST_URL_SECRET')
    ]) {

        env.KAFKA_IP = KAFKA_IP_SECRET
        env.LOG_FILE_PATH = LOG_FILE_PATH_SECRET
        env.REST_URL = REST_URL_SECRET
        env.LOCAL_REGISTRY = REGISTRY

    def runStageWithCleanup = { stageName, body ->
        stage(stageName) {
            sh '''
                test -n "${CONTAINER_NAME_PREFIX:-}" || {
                    echo "[ERROR] CONTAINER_NAME_PREFIX is empty; refusing cleanup."
                    exit 1
                }
                echo "[PRE] Cleaning up containers with prefix ${CONTAINER_NAME_PREFIX}..."
                docker ps -a --filter "name=^${CONTAINER_NAME_PREFIX}_" -q | xargs -r docker rm -f
                docker system prune -f || echo "[WARN] docker system prune failed; continuing because cleanup is non-blocking."
            '''
            body()
        }
    }

    stage('Checkout') {
        checkout scm
        env.OSS_SOURCE_REVISION = sh(script: 'git rev-parse HEAD', returnStdout: true).trim()
    }

    stage('Build Docker Image') {
    sh '''
        docker image rm -f "$IMAGE_NAME:$BUILD_IMAGE_TAG" "$IMAGE_NAME:$LATEST_IMAGE_TAG" >/dev/null 2>&1 || true
        docker build -f ShortTermPlanning/Dockerfile \\
            --build-arg DOCKER_REGISTRY="$LOCAL_REGISTRY" \\
            --build-arg BUILD_DATE="\$(date -u +'%Y-%m-%dT%H:%M:%SZ')" \\
            --build-arg JENKINS_BUILD_ID="$BUILD_ID" \\
            -t "$IMAGE_NAME:$BUILD_IMAGE_TAG" .
        docker tag "$IMAGE_NAME:$BUILD_IMAGE_TAG" "$IMAGE_NAME:$LATEST_IMAGE_TAG"
    '''
    }

    stage('Verify Image Imports') {
        sh '''
        docker run --rm "$IMAGE_NAME:$IMAGE_TAG" \\
          python -c 'from dynreact.base.model import Site, Snapshot; from dynreact.shortterm import short_term_planning'
        '''
    }

    stage('OSS Snapshot Readiness') {
        // Validate actual data before publishing an image or launching parents.
        sh '''
        set +x
        docker run --rm --network host \\
          -e REST_URL -e SNAPSHOT_VERSION \\
          -e SCENARIO_4_5_EQUIPMENT -e SCENARIO_6_EQUIPMENT \\
          -e SCENARIO_7_EQUIPMENTS -e SCENARIO_8_EQUIPMENTS -e SCENARIO_8_ORDER_ID \\
          -v "${WORKSPACE}/ShortTermPlanning/extras/snapshot_preflight.py:/tmp/snapshot_preflight.py:ro" \\
          "$IMAGE_NAME:$IMAGE_TAG" \\
          python /tmp/snapshot_preflight.py
        '''
    }

    stage('Shared Messaging Regression') {
        // Exercise the exact caller/common/LOG implementation shipped to replicas.
        // Unit checks need neither a Docker socket nor application services.
        sh '''
        docker run --rm --network host \\
          -v "${WORKSPACE}:/repo:ro" \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e KAFKA_IP \\
          -e MESSAGING_TEST_KAFKA=1 \\
          "$IMAGE_NAME:$IMAGE_TAG" \\
          python -m pytest -q -p no:cacheprovider --import-mode=importlib \\
            /repo/ShortTermPlanning/tests/unit_tests/test_shared_messaging.py \\
            /repo/ShortTermPlanning/tests/unit_tests/test_cli_lifecycle.py \\
            /repo/ShortTermPlanning/tests/unit_tests/test_snapshot_preflight.py \\
            /repo/ShortTermPlanning/tests/integration_test/test_exit_cleanup.py \\
            /repo/ShortTermPlanning/tests/integration_test/test_shared_messaging_kafka.py
        '''
    }

    // ---------------------------------------------------------------------
    // Quality gate: unit tests and coverage of the code shipped in the image.
    // Test failures stop the pipeline before the image is published; coverage
    // below COVERAGE_MIN marks the build UNSTABLE (visible feedback, ratchet).
    // Reports are archived with the build and published as JUnit results.
    // ---------------------------------------------------------------------
    stage('Unit Tests & Coverage') {
        env.COVERAGE_MIN = env.COVERAGE_MIN ?: '55'
        sh '''
        rm -rf "${WORKSPACE}/reports" && mkdir -p "${WORKSPACE}/reports"
        docker run --rm --network host \\
          --user "$(id -u):$(id -g)" \\
          -v "${WORKSPACE}:/repo:ro" \\
          -v "${WORKSPACE}/reports:/reports:rw" \\
          -e HOME=/tmp \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e COVERAGE_FILE=/reports/.coverage \\
          -e COVERAGE_MIN \\
          "$IMAGE_NAME:$IMAGE_TAG" \\
          bash -c 'set -euo pipefail
                   pip install -q --target /tmp/qa-tools "pytest-cov==7.1.0"
                   export PYTHONPATH="/tmp/qa-tools:${PYTHONPATH:-}"
                   # test_auction_model.py covers dynreact.auction (GUI side), which is not
                   # shipped in the agent image; it runs in the GitHub Actions CI instead.
                   python -m pytest -q -p no:cacheprovider --import-mode=importlib \\
                     /repo/ShortTermPlanning/tests/unit_tests \\
                     --ignore=/repo/ShortTermPlanning/tests/unit_tests/test_auction_model.py \\
                     --cov=dynreact.shortterm --cov-branch \\
                     --cov-report=term --cov-report=xml:/reports/stp-coverage.xml \\
                     --junitxml=/reports/stp-unit-junit.xml
                   rc=0
                   python -m coverage report --fail-under="$COVERAGE_MIN" > /reports/coverage-gate.txt || rc=$?
                   echo "$rc" > /reports/coverage-gate.rc'
        '''
        catchError(buildResult: 'UNSTABLE', stageResult: 'UNSTABLE') {
            sh 'tail -n 3 reports/coverage-gate.txt; echo "Coverage gate: ${COVERAGE_MIN}%"; exit "$(cat reports/coverage-gate.rc)"'
        }
    }

    // ---------------------------------------------------------------------
    // Supply chain: SBOM (CycloneDX) and known-vulnerability audit of the
    // exact Python environment inside the image, plus a provenance record
    // linking image, source revision and build. Findings mark the build
    // UNSTABLE but never block a delivery.
    // ---------------------------------------------------------------------
    stage('Supply-chain Audit (SBOM)') {
        catchError(buildResult: 'UNSTABLE', stageResult: 'UNSTABLE') {
            sh '''
            mkdir -p "${WORKSPACE}/reports"
            docker run --rm "$IMAGE_NAME:$IMAGE_TAG" pip freeze --exclude-editable > "${WORKSPACE}/reports/image-resolved.txt"
            docker image inspect "$IMAGE_NAME:$IMAGE_TAG" --format '{"image_id":"{{.Id}}","created":"{{.Created}}"}' > "${WORKSPACE}/reports/image-inspect.json"
            printf '{"image":"%s","build_tag":"%s","source_revision":"%s","jenkins_build":"%s"}\\n' \\
              "$IMAGE_NAME" "$BUILD_IMAGE_TAG" "${OSS_SOURCE_REVISION:-unknown}" "$BUILD_URL" > "${WORKSPACE}/reports/provenance.json"
            docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \\
              -v "${WORKSPACE}/reports:/reports:rw" python:3.12-slim \\
              sh -c 'pip install -q --target /tmp/qa-tools pip-audit==2.10.1 cyclonedx-bom==9.0.2 &&
                     export PYTHONPATH=/tmp/qa-tools &&
                     python -m cyclonedx_py requirements /reports/image-resolved.txt \\
                       --output-format JSON --output-file /reports/image-sbom.cdx.json &&
                     python -m pip_audit -r /reports/image-resolved.txt --no-deps --disable-pip \\
                       --progress-spinner off --format json --output /reports/image-pip-audit.json'
            '''
        }
    }

    stage('Publish Quality Reports') {
        archiveArtifacts artifacts: 'reports/**', allowEmptyArchive: true, fingerprint: true
        try {
            junit allowEmptyResults: true, testResults: 'reports/*junit*.xml'
        } catch (err) {
            echo "[WARN] JUnit publisher not available: ${err}"
        }
    }

    stage('Tag & Push Image') {
        sh '''
        docker tag "$IMAGE_NAME:$BUILD_IMAGE_TAG" "$LOCAL_REGISTRY$IMAGE_NAME:$BUILD_IMAGE_TAG"
        docker tag "$IMAGE_NAME:$BUILD_IMAGE_TAG" "$LOCAL_REGISTRY$IMAGE_NAME:$LATEST_IMAGE_TAG"
        docker tag "$IMAGE_NAME:$BUILD_IMAGE_TAG" "$LOCAL_REGISTRY$IMAGE_NAME:$OSS_SOURCE_REVISION"
        docker push "$LOCAL_REGISTRY$IMAGE_NAME:$BUILD_IMAGE_TAG"
        docker push "$LOCAL_REGISTRY$IMAGE_NAME:$OSS_SOURCE_REVISION"
        docker push "$LOCAL_REGISTRY$IMAGE_NAME:$LATEST_IMAGE_TAG"
        '''
    }

    stage('Verify Runtime Image') {
        sh '''
        echo "Runtime image: $LOCAL_REGISTRY$IMAGE_NAME:$BUILD_IMAGE_TAG"
        docker image inspect "$LOCAL_REGISTRY$IMAGE_NAME:$BUILD_IMAGE_TAG" --format 'RepoTags={{.RepoTags}}'
        docker image inspect "$LOCAL_REGISTRY$IMAGE_NAME:$BUILD_IMAGE_TAG" --format 'BuildId={{index .Config.Labels "es.upm.etsii.jenkins-pi.dynreact.build_id"}}'
        '''
    }

    stage('Kafka Connectivity Preflight') {
        sh '''
        set +x
        docker run --rm --network host \\
          -e KAFKA_IP \\
          -v "${WORKSPACE}/ShortTermPlanning/extras/kafka_preflight.py:/tmp/kafka_preflight.py:ro" \\
          "$LOCAL_REGISTRY$IMAGE_NAME:$BUILD_IMAGE_TAG" \\
          python /tmp/kafka_preflight.py
        '''
    }


    stage('Replace BASE agents') {
        sh '''
        docker rm -f \
          "${CONTAINER_NAME_PREFIX}_LOG_Base" \
          "${CONTAINER_NAME_PREFIX}_EQUIPMENT_Base" \
          "${CONTAINER_NAME_PREFIX}_MATERIAL_Base" >/dev/null 2>&1 || true

        docker run --rm \\
          --network host \\
          -v /var/run/docker.sock:/var/run/docker.sock:rw \\
          -v ${WORKSPACE}:/repo:ro \\
          -v /var/log/dynreact-logs:/var/log/dynreact-logs:rw,rshared \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e PYTHONPYCACHEPREFIX=/tmp/pycache \\
          -e KAFKA_TOPIC_PREFIX="$TEST_KAFKA_TOPIC_PREFIX" \\
          -e TOPIC_GEN="$TEST_TOPIC_GEN" \\
          -e TOPIC_CALLBACK="$TEST_TOPIC_CALLBACK" \\
          -e KAFKA_IP="$KAFKA_IP" \\
          -e LOG_FILE_PATH="$LOG_FILE_PATH" \\
          -e REST_URL="$REST_URL" \\
          -e PERF_URL="$PERF_URL" \\
          -e TRANSPORT_TIMES_URL="$TRANSPORT_TIMES_URL" \\
          -e SHORT_TERM_PLANNING_PARAMS="$SHORT_TERM_PLANNING_PARAMS" \\
          -e EXPECTED_STP_PROFILE="$EXPECTED_STP_PROFILE" \\
          -e CONTAINER_NAME_PREFIX="$CONTAINER_NAME_PREFIX" \\
          -e LOCAL_REGISTRY="$LOCAL_REGISTRY" \\
          -e IMAGE_NAME="$IMAGE_NAME" \\
          -e IMAGE_TAG="$IMAGE_TAG" \\
          -e DOCKER_NETWORK="$DOCKER_NETWORK" \\
          --user "0:0" \\
          "$LOCAL_REGISTRY$IMAGE_NAME:$IMAGE_TAG" \\
          python -m dynreact.shortterm.replace_base -v 3 -g 111
        '''
    }

runStageWithCleanup('Run Scenario 0') {
    def vars = ['KAFKA_IP', 'LOG_FILE_PATH', 'REST_URL', 'PERF_URL', 'TRANSPORT_TIMES_URL', 'SHORT_TERM_PLANNING_PARAMS', 'SNAPSHOT_VERSION', 'CONTAINER_NAME_PREFIX']
    def envArgs = vars.collect { varName -> "-e ${varName}=\"${env.getProperty(varName)}\"" }.join(' ')

    sh """
        docker run --rm \\
          --network host \\
          -v /var/run/docker.sock:/var/run/docker.sock:rw \\
          -v ${WORKSPACE}:/repo:ro \\
          -v ${WORKSPACE}/ShortTermPlanning/dynreact/shortterm/short_term_planning.py:/app/shortterm/dynreact/shortterm/short_term_planning.py:ro \\
          -v ${WORKSPACE}/ShortTermPlanning/tests/:/app/shortterm/dynreact/tests/:rw \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e PYTHONPYCACHEPREFIX=/tmp/pycache \\
          -e KAFKA_TOPIC_PREFIX="$TEST_KAFKA_TOPIC_PREFIX" \\
          -e TOPIC_GEN="$TEST_TOPIC_GEN" \\
          -e TOPIC_CALLBACK="$TEST_TOPIC_CALLBACK" \\
          -e PIP_CACHE_DIR=/tmp/pip-cache \\
          --user "0:0" \\
          ${envArgs} \\
          ${LOCAL_REGISTRY}${IMAGE_NAME}:${BUILD_IMAGE_TAG} \\
          bash -lc 'set -euo pipefail
                source .venv/bin/activate
                   cd /app/shortterm/dynreact/tests/integration_test
                pytest -s -p no:cacheprovider test_auction.py::test_scenario_00
      '
    """
    }


    runStageWithCleanup('Run Scenario 1') {
        def vars = ['KAFKA_IP', 'LOG_FILE_PATH', 'REST_URL', 'PERF_URL', 'TRANSPORT_TIMES_URL', 'SHORT_TERM_PLANNING_PARAMS', 'SNAPSHOT_VERSION', 'EXPECTED_STP_PROFILE', 'CONTAINER_NAME_PREFIX']
        def envArgs = vars.collect { varName -> "-e ${varName}=\"${env.getProperty(varName)}\"" }.join(' ')
        sh """
        # Run container to execute tests
        docker run --rm \\
          --network host \\
          -v /var/run/docker.sock:/var/run/docker.sock:rw \\
          -v "$WORKSPACE:/repo:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/dynreact/shortterm/short_term_planning.py:/app/shortterm/dynreact/shortterm/short_term_planning.py:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/tests/:/app/shortterm/dynreact/tests/:rw" \\
          -v "/var/log/dynreact-logs:/var/log/dynreact-logs:rw,rshared" \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e PYTHONPYCACHEPREFIX=/tmp/pycache \\
          -e KAFKA_TOPIC_PREFIX="$TEST_KAFKA_TOPIC_PREFIX" \\
          -e TOPIC_GEN="$TEST_TOPIC_GEN" \\
          -e TOPIC_CALLBACK="$TEST_TOPIC_CALLBACK" \\
          --user "0:0" \\
          ${envArgs} \\
          "${LOCAL_REGISTRY}${IMAGE_NAME}:${BUILD_IMAGE_TAG}" \\
          bash -lc 'set -euo pipefail
                   python -m venv /tmp/venv
                   source .venv/bin/activate
                   cd /app/shortterm/dynreact/tests/integration_test 
                   pytest -s  -p no:cacheprovider test_auction.py::test_scenario_01
         '
        """
    }

    runStageWithCleanup('Run Scenario 2') {
        def vars = ['KAFKA_IP', 'LOG_FILE_PATH', 'REST_URL', 'PERF_URL', 'TRANSPORT_TIMES_URL', 'SHORT_TERM_PLANNING_PARAMS', 'SNAPSHOT_VERSION', 'CONTAINER_NAME_PREFIX']
        def envArgs = vars.collect { varName -> "-e ${varName}=\"${env.getProperty(varName)}\"" }.join(' ')
        sh """
        # Run container to execute tests
        docker run --rm \\
          --network host \\
          -v /var/run/docker.sock:/var/run/docker.sock:rw \\
          -v "$WORKSPACE:/repo:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/dynreact/shortterm/short_term_planning.py:/app/shortterm/dynreact/shortterm/short_term_planning.py:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/tests/:/app/shortterm/dynreact/tests/:rw" \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e PYTHONPYCACHEPREFIX=/tmp/pycache \\
          -e KAFKA_TOPIC_PREFIX="$TEST_KAFKA_TOPIC_PREFIX" \\
          -e TOPIC_GEN="$TEST_TOPIC_GEN" \\
          -e TOPIC_CALLBACK="$TEST_TOPIC_CALLBACK" \\
          --user "0:0" \\
          ${envArgs} \\
          "${LOCAL_REGISTRY}${IMAGE_NAME}:${BUILD_IMAGE_TAG}" \\
          bash -lc 'set -euo pipefail
                   python -m venv /tmp/venv
                   source .venv/bin/activate
                   cd /app/shortterm/dynreact/tests/integration_test 
                   pytest -s -p no:cacheprovider test_auction.py::test_scenario_02
         '
        """
    }

    runStageWithCleanup('Run Scenario 3') {
        def vars = ['KAFKA_IP', 'LOG_FILE_PATH', 'REST_URL', 'PERF_URL', 'TRANSPORT_TIMES_URL', 'SHORT_TERM_PLANNING_PARAMS', 'SNAPSHOT_VERSION', 'CONTAINER_NAME_PREFIX']
        def envArgs = vars.collect { varName -> "-e ${varName}=\"${env.getProperty(varName)}\"" }.join(' ')
        sh """
        # Run container to execute tests
        docker run --rm \\
          --network host \\
          -v /var/run/docker.sock:/var/run/docker.sock:rw \\
          -v "$WORKSPACE:/repo:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/pyproject.toml:/app/pyproject.toml:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/dynreact/shortterm/short_term_planning.py:/app/shortterm/dynreact/shortterm/short_term_planning.py:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/tests/:/app/shortterm/dynreact/tests/:rw" \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e PYTHONPYCACHEPREFIX=/tmp/pycache \\
          -e KAFKA_TOPIC_PREFIX="$TEST_KAFKA_TOPIC_PREFIX" \\
          -e TOPIC_GEN="$TEST_TOPIC_GEN" \\
          -e TOPIC_CALLBACK="$TEST_TOPIC_CALLBACK" \\
          ${envArgs} \\
          --user "0:0" \\
          "${LOCAL_REGISTRY}${IMAGE_NAME}:${BUILD_IMAGE_TAG}" \\
          bash -lc 'set -euo pipefail
                   python -m venv /tmp/venv
                   source .venv/bin/activate
                   cd /app/shortterm/dynreact/tests/integration_test 
                   pytest -s -p no:cacheprovider test_auction.py::test_scenario_03
         '
        """
    }

    runStageWithCleanup('Run Scenario 4') {
        def vars = ['KAFKA_IP', 'LOG_FILE_PATH', 'REST_URL', 'PERF_URL', 'TRANSPORT_TIMES_URL', 'SHORT_TERM_PLANNING_PARAMS', 'SNAPSHOT_VERSION', 'CONTAINER_NAME_PREFIX', 'SCENARIO_4_5_EQUIPMENT']
        def envArgs = vars.collect { varName -> "-e ${varName}=\"${env.getProperty(varName)}\"" }.join(' ')
        sh """
        # Run container to execute tests
        docker run --rm \\
          --network host \\
          -v /var/run/docker.sock:/var/run/docker.sock:rw \\
          -v "$WORKSPACE:/repo:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/pyproject.toml:/app/pyproject.toml:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/dynreact/shortterm/short_term_planning.py:/app/shortterm/dynreact/shortterm/short_term_planning.py:ro" \\
          -v "$WORKSPACE/DynReActService/data/:/app/shortterm/dynreact/data/:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/tests/:/app/shortterm/dynreact/tests/:rw" \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e PYTHONPYCACHEPREFIX=/tmp/pycache \\
          -e KAFKA_TOPIC_PREFIX="$TEST_KAFKA_TOPIC_PREFIX" \\
          -e TOPIC_GEN="$TEST_TOPIC_GEN" \\
          -e TOPIC_CALLBACK="$TEST_TOPIC_CALLBACK" \\
          ${envArgs} \\
          --user "0:0" \\
          "${LOCAL_REGISTRY}${IMAGE_NAME}:${BUILD_IMAGE_TAG}" \\
          bash -lc 'set -euo pipefail
                   python -m venv /tmp/venv
                   source .venv/bin/activate
                   cd /app/shortterm
                   pytest -s -p no:cacheprovider dynreact/tests/integration_test/test_auction.py::test_scenario_04
         '
        """
    }

    runStageWithCleanup('Run Scenario 5') {
        def vars = ['KAFKA_IP', 'LOG_FILE_PATH', 'REST_URL', 'PERF_URL', 'TRANSPORT_TIMES_URL', 'SHORT_TERM_PLANNING_PARAMS', 'SNAPSHOT_VERSION', 'CONTAINER_NAME_PREFIX', 'SCENARIO_4_5_EQUIPMENT']
        def envArgs = vars.collect { varName -> "-e ${varName}=\"${env.getProperty(varName)}\"" }.join(' ')
        sh """
        # Run container to execute tests
        docker run --rm \\
          --network host \\
          -v /var/run/docker.sock:/var/run/docker.sock:rw \\
          -v "$WORKSPACE:/repo:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/pyproject.toml:/app/pyproject.toml:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/dynreact/shortterm/short_term_planning.py:/app/shortterm/dynreact/shortterm/short_term_planning.py:ro" \\
          -v "$WORKSPACE/DynReActService/data/:/app/shortterm/dynreact/data/:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/tests/:/app/shortterm/dynreact/tests/:rw" \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e PYTHONPYCACHEPREFIX=/tmp/pycache \\
          -e KAFKA_TOPIC_PREFIX="$TEST_KAFKA_TOPIC_PREFIX" \\
          -e TOPIC_GEN="$TEST_TOPIC_GEN" \\
          -e TOPIC_CALLBACK="$TEST_TOPIC_CALLBACK" \\
          -e REMOTE_BASE_AGENTS="1" \\
          ${envArgs} \\
          --user "0:0" \\
          "${LOCAL_REGISTRY}${IMAGE_NAME}:${BUILD_IMAGE_TAG}" \\
          bash -lc 'set -euo pipefail
                   source .venv/bin/activate
                   cd /app/shortterm
                   pytest -s -p no:cacheprovider dynreact/tests/integration_test/test_auction.py::test_scenario_05
         '
        """
    }

    runStageWithCleanup('Run Scenario 6') {
        def vars = ['KAFKA_IP', 'LOG_FILE_PATH', 'REST_URL', 'PERF_URL', 'TRANSPORT_TIMES_URL', 'SHORT_TERM_PLANNING_PARAMS', 'SNAPSHOT_VERSION', 'CONTAINER_NAME_PREFIX', 'SCENARIO_6_EQUIPMENT']
        def envArgs = vars.collect { varName -> "-e ${varName}=\"${env.getProperty(varName)}\"" }.join(' ')
        sh """
        # Run container to execute tests
        docker run --rm \\
          --network host \\
          -v /var/run/docker.sock:/var/run/docker.sock:rw \\
          -v "$WORKSPACE:/repo:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/pyproject.toml:/app/pyproject.toml:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/dynreact/shortterm/short_term_planning.py:/app/shortterm/dynreact/shortterm/short_term_planning.py:ro" \\
          -v "$WORKSPACE/DynReActService/data/:/app/shortterm/dynreact/data/:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/tests/:/app/shortterm/dynreact/tests/:rw" \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e PYTHONPYCACHEPREFIX=/tmp/pycache \\
          -e KAFKA_TOPIC_PREFIX="$TEST_KAFKA_TOPIC_PREFIX" \\
          -e TOPIC_GEN="$TEST_TOPIC_GEN" \\
          -e TOPIC_CALLBACK="$TEST_TOPIC_CALLBACK" \\
          -e REMOTE_BASE_AGENTS="1" \\
          ${envArgs} \\
          --user "0:0" \\
          "${LOCAL_REGISTRY}${IMAGE_NAME}:${BUILD_IMAGE_TAG}" \\
          bash -lc 'set -euo pipefail
                   source .venv/bin/activate
                   cd /app/shortterm
                   pytest -s -p no:cacheprovider dynreact/tests/integration_test/test_auction.py::test_scenario_06
         '
        """
    }

    runStageWithCleanup('Run Scenario 7') {
        def vars = ['KAFKA_IP', 'LOG_FILE_PATH', 'REST_URL', 'PERF_URL', 'TRANSPORT_TIMES_URL', 'SHORT_TERM_PLANNING_PARAMS', 'SNAPSHOT_VERSION', 'CONTAINER_NAME_PREFIX', 'SCENARIO_7_EQUIPMENTS']
        def envArgs = vars.collect { varName -> "-e ${varName}=\"${env.getProperty(varName)}\"" }.join(' ')
        sh """
        # Run container to execute tests
        docker run --rm \\
          --network host \\
          -v /var/run/docker.sock:/var/run/docker.sock:rw \\
          -v "$WORKSPACE:/repo:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/pyproject.toml:/app/pyproject.toml:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/dynreact/shortterm/short_term_planning.py:/app/shortterm/dynreact/shortterm/short_term_planning.py:ro" \\
          -v "$WORKSPACE/DynReActService/data/:/app/shortterm/dynreact/data/:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/tests/:/app/shortterm/dynreact/tests/:rw" \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e PYTHONPYCACHEPREFIX=/tmp/pycache \\
          -e KAFKA_TOPIC_PREFIX="$TEST_KAFKA_TOPIC_PREFIX" \\
          -e TOPIC_GEN="$TEST_TOPIC_GEN" \\
          -e TOPIC_CALLBACK="$TEST_TOPIC_CALLBACK" \\
          -e REMOTE_BASE_AGENTS="1" \\
          ${envArgs} \\
          --user "0:0" \\
          "${LOCAL_REGISTRY}${IMAGE_NAME}:${BUILD_IMAGE_TAG}" \\
          bash -lc 'set -euo pipefail
                   source .venv/bin/activate
                   cd /app/shortterm
                   pytest -s -p no:cacheprovider dynreact/tests/integration_test/test_auction.py::test_scenario_07
         '
        """
    }

    runStageWithCleanup('Run Scenario 8') {
        def vars = ['KAFKA_IP', 'LOG_FILE_PATH', 'REST_URL', 'PERF_URL', 'TRANSPORT_TIMES_URL', 'SHORT_TERM_PLANNING_PARAMS', 'SNAPSHOT_VERSION', 'CONTAINER_NAME_PREFIX', 'SCENARIO_8_EQUIPMENTS', 'SCENARIO_8_ORDER_ID']
        def envArgs = vars.collect { varName -> "-e ${varName}=\"${env.getProperty(varName)}\"" }.join(' ')
        sh """
        # Run container to execute tests
        docker run --rm \\
          --network host \\
          -v /var/run/docker.sock:/var/run/docker.sock:rw \\
          -v "$WORKSPACE:/repo:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/pyproject.toml:/app/pyproject.toml:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/dynreact/shortterm/short_term_planning.py:/app/shortterm/dynreact/shortterm/short_term_planning.py:ro" \\
          -v "$WORKSPACE/DynReActService/data/:/app/shortterm/dynreact/data/:ro" \\
          -v "$WORKSPACE/ShortTermPlanning/tests/:/app/shortterm/dynreact/tests/:rw" \\
          -e PYTHONDONTWRITEBYTECODE=1 \\
          -e PYTHONPYCACHEPREFIX=/tmp/pycache \\
          -e KAFKA_TOPIC_PREFIX="$TEST_KAFKA_TOPIC_PREFIX" \\
          -e TOPIC_GEN="$TEST_TOPIC_GEN" \\
          -e TOPIC_CALLBACK="$TEST_TOPIC_CALLBACK" \\
          -e REMOTE_BASE_AGENTS="1" \\
          ${envArgs} \\
          --user "0:0" \\
          "${LOCAL_REGISTRY}${IMAGE_NAME}:${BUILD_IMAGE_TAG}" \\
          bash -lc 'set -euo pipefail
                   source .venv/bin/activate
                   cd /app/shortterm
                   pytest -s -p no:cacheprovider dynreact/tests/integration_test/test_auction.py::test_scenario_08
         '
        """
    }
  }
}

