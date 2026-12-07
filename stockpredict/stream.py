import json
import logging
import os
import re
from functools import lru_cache

from confluent_kafka import Consumer, KafkaError, KafkaException, Producer
from confluent_kafka.admin import AdminClient, NewTopic

from .events import MODEL_DIR, MODEL_ID, TOPIC, normalize

LOG = logging.getLogger(__name__)
DATASET = re.compile(r'(?:live|[a-z0-9][a-z0-9-]{0,63})\Z')
CONFIG = {'bootstrap.servers': os.getenv('KAFKA_BOOTSTRAP_SERVERS', 'localhost:9092')}


def ensure_topic():
    admin = AdminClient(CONFIG)
    future = admin.create_topics([NewTopic(TOPIC, 1, 1)], request_timeout=15)[TOPIC]
    try:
        future.result()
    except KafkaException as error:
        if error.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
            raise


def publish(events, dataset='live', *, replay=False):
    if not DATASET.fullmatch(dataset) or replay == (dataset == 'live'):
        raise ValueError('Use live for ingestion or a distinct lowercase name for replay')
    ensure_topic()
    producer = Producer({**CONFIG, 'enable.idempotence': True, 'message.timeout.ms': 30000})
    errors = []

    def delivered(error, _message):
        if error:
            errors.append(str(error))

    def send(payload):
        payload = json.dumps(dict(payload, dataset=dataset)).encode()
        while True:
            try:
                producer.produce(TOPIC, key=dataset, value=payload, on_delivery=delivered)
                break
            except BufferError:
                producer.poll(0.5)
        producer.poll(0)

    def flush():
        if producer.flush(35) or errors:
            raise RuntimeError(f'Kafka delivery failed: {errors[:1]}')

    if replay:
        send({'marker': 'start', 'total': len(events)})
    for event in events:
        send({'event': event})
    flush()
    if replay:
        send({'marker': 'end', 'total': len(events)})
        flush()


@lru_cache(maxsize=1)
def classifier():
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer, pipeline

    torch.set_num_threads(min(4, torch.get_num_threads()))
    tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR, local_files_only=True)
    model = AutoModelForSequenceClassification.from_pretrained(MODEL_DIR, local_files_only=True)
    return pipeline('text-classification', model=model, tokenizer=tokenizer, device=-1)


@lru_cache(maxsize=4096)
def score(text):
    output = classifier()(text, top_k=None, truncation=True, max_length=512)
    return {item['label'].lower(): item['score'] for item in output}


def apply_messages(store, messages):
    events, replays = [], []
    with store.connect() as db:
        for message in messages:
            if message.error():
                raise KafkaException(message.error())
            try:
                payload = json.loads(message.value())
                dataset = payload['dataset']
                if not DATASET.fullmatch(dataset):
                    raise ValueError('Invalid dataset')
                marker = payload.get('marker')
                if marker in {'start', 'end'} and dataset != 'live':
                    replays.append((dataset, int(payload['total']), marker == 'end'))
                    continue
                event = normalize(payload['event'])
            except (ValueError, KeyError, TypeError):
                LOG.exception('Skipping invalid Kafka record at offset %s', message.offset())
                continue
            if store.contains(db, dataset, event['id'], event['available']):
                continue
            if event['kind'] == 'news':
                event['sentiment'] = score(event['text'])
                event['sentiment_model'] = MODEL_ID
            events.append((dataset, event))
    store.record_batch(events, replays)


def consume(store, stop, status):
    while not stop.is_set():
        consumer = None
        try:
            ensure_topic()
            consumer = Consumer({**CONFIG, 'group.id': 'forecast-store-v1',
                                 'auto.offset.reset': 'earliest', 'enable.auto.commit': False})
            consumer.subscribe([TOPIC])
            while not stop.is_set():
                messages = consumer.consume(num_messages=150, timeout=1)
                if messages:
                    apply_messages(store, messages)
                    consumer.commit(message=messages[-1], asynchronous=False)
                status['kafka'] = 'Connected'
        except Exception as error:
            status['kafka'] = f'Processing paused: {type(error).__name__}'
            LOG.exception('Kafka processing will retry')
            stop.wait(5)
        finally:
            if consumer:
                consumer.close()
